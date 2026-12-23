//! The encoder: one walk over a value that writes into a sink. Two sinks
//! exist, one builds Python dicts and lists (the dump), one builds a
//! snapshot tree. The rules exist once, here.
//!
//! The walk keeps its own stack of frames on the heap, so the depth of a
//! value never reaches the stack of the thread.

use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::Arc;

use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyBytes, PyDict, PyFloat, PyFrozenSet, PyInt, PyIterator, PyList, PySet, PyString,
    PyTuple, PyType, PyWeakrefReference,
};
use pyo3::{PyTraverseError, PyVisit};

use crate::dec128::{encode_decimal, plain_bid};
use crate::node::{node_from_py, Key, Node};
use crate::order;
use crate::shared::{counted, decimal128_class, object_id_class, Errors, MAX_DEPTH};

// --- the table and the setup the Python side gives ---

/// What a value that is kept as it is becomes in a snapshot: known from the
/// type of its row, so the tree does not ask again.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum KeepKind {
    /// None, bool, int, float, str: told apart by the tree
    Basic,
    /// an ObjectId or a Decimal128: the tree reads the bytes
    Bson,
    /// any other object: kept as the same object
    Object,
}

pub enum Action {
    Keep(KeepKind),
    Text,
    Attr(Py<PyString>),
    Method(Py<PyString>),
    Call(Py<PyAny>),
    Decimal,
    Date,
    Enum,
    /// Call the named method and encode what it returns, again by the table
    /// (a wrapper type: `Sensitive[T].reveal()`).
    Unwrap(Py<PyString>),
}

pub struct Row {
    pub ty: Py<PyType>,
    pub action: Action,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Row(usize),
    Document,
    RootModel,
    Model,
    Mapping,
    Iterable,
    Set,
    Unsupported,
}

impl Kind {
    /// The kind as a whole number for the cache: the index of a row, or a
    /// negative number for every other kind.
    fn code(self) -> isize {
        match self {
            Kind::Row(index) => index as isize,
            Kind::Document => -1,
            Kind::RootModel => -2,
            Kind::Model => -3,
            Kind::Mapping => -4,
            Kind::Iterable => -5,
            Kind::Unsupported => -6,
            Kind::Set => -7,
        }
    }

    fn from_code(code: isize) -> Kind {
        match code {
            -1 => Kind::Document,
            -2 => Kind::RootModel,
            -3 => Kind::Model,
            -4 => Kind::Mapping,
            -5 => Kind::Iterable,
            -6 => Kind::Unsupported,
            -7 => Kind::Set,
            index => Kind::Row(index as usize),
        }
    }
}

/// Whether the class was made at run time (a `class` statement, `type(...)`):
/// only such a class can die. The built-in and extension types (int, str,
/// dict, datetime, ObjectId ...) live as long as the process, so their
/// entries are kept by the type itself, the plain and cheap way.
fn is_heap_type(ty: &Bound<'_, PyType>) -> bool {
    // SAFETY: `ty` is a live type object; the call only reads its flags
    unsafe { pyo3::ffi::PyType_GetFlags(ty.as_type_ptr()) & pyo3::ffi::Py_TPFLAGS_HEAPTYPE != 0 }
}

/// A plan as a Python object, so that a dict can keep it.
#[pyclass(frozen, module = "beanie_core._native")]
pub struct PlanBox(Arc<ClassPlan>);

/// The callback of the weak reference to a class: when the class dies it
/// drops the entries of that class from both tables. The entry is dropped
/// only if it still belongs to the dead reference, never one that a new class
/// stored under the same address.
#[pyclass(frozen, module = "beanie_core._native")]
pub struct Forgetter {
    id: usize,
    kinds: Py<PyDict>,
    plans: Py<PyDict>,
}

#[pymethods]
impl Forgetter {
    /// The tables hold the weak references that hold this callback, which
    /// holds the tables: a cycle the garbage collector must be able to see,
    /// or every encoder that is thrown away would leak its tables.
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.kinds)?;
        visit.call(&self.plans)?;
        Ok(())
    }

    fn __call__(&self, py: Python<'_>, dead: &Bound<'_, PyAny>) -> PyResult<()> {
        for table in [&self.kinds, &self.plans] {
            let table = table.bind(py);
            if let Some(entry) = table.get_item(self.id)? {
                let entry = entry.downcast_into::<PyTuple>()?;
                if entry.get_item(0)?.is(dead) {
                    table.del_item(self.id)?;
                }
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Link {
    None,
    Direct,
    List,
    Back,
}

pub struct FieldPlan {
    name: Py<PyString>,
    key: Py<PyString>,
    key_text: Arc<str>,
    exclude: bool,
    link: Link,
}

/// What the module learned about a model class.
pub struct ClassPlan {
    fields: Vec<FieldPlan>,
    class_id: Option<(Py<PyString>, Arc<str>, Py<PyAny>)>,
    encoders: Option<Arc<Custom>>,
    pub uses_revision: bool,
    /// the key the revision is stored under (`revision_id` by default)
    pub revision_key: Arc<str>,
    /// two fields (or a field and the class id) write the same key
    can_collide: bool,
}

/// The classes the module has to recognise, given by the Python side.
pub struct Classes {
    pub document: Py<PyType>,
    pub model: Py<PyType>,
    pub root_model: Py<PyType>,
    pub mapping: Py<PyAny>,
    pub iterable: Py<PyAny>,
    pub enum_class: Py<PyAny>,
    pub link: Py<PyAny>,
    pub datetime: Py<PyAny>,
    /// `dataclasses.is_dataclass`: a dataclass is written like a model
    pub is_dataclass: Py<PyAny>,
    /// the fields of a model or a dataclass as (name, alias or None, excluded)
    pub fields: Py<PyAny>,
}

pub struct Setup {
    rows: Vec<Row>,
    classes: Classes,
    describe: Py<PyAny>,
    pub errors: Arc<Errors>,
    /// what is known of each class: its kind (a number), and its plan. A class
    /// made at run time is kept by its address: (weak reference to the class,
    /// answer); the reference does not keep the class alive and drops the
    /// entry when the class dies. A built-in or extension type (it never
    /// dies) is the key itself.
    kinds: Py<PyDict>,
    plans: Py<PyDict>,
}

// --- custom encoders: the exact type first, then the order of the mapping ---

pub struct Custom {
    ordered: Vec<(Py<PyAny>, Py<PyAny>)>,
    exact: HashMap<usize, usize>,
}

impl Custom {
    pub fn from_mapping(mapping: &Bound<'_, PyAny>) -> PyResult<Option<Arc<Custom>>> {
        if mapping.is_none() || mapping.len()? == 0 {
            return Ok(None);
        }
        let mut ordered = Vec::new();
        let mut exact = HashMap::new();
        for entry in mapping.call_method0("items")?.try_iter()? {
            let entry = entry?;
            let pair = entry.downcast::<PyTuple>()?;
            let (ty, function) = (pair.get_item(0)?, pair.get_item(1)?);
            exact.entry(ty.as_ptr() as usize).or_insert(ordered.len());
            ordered.push((ty.unbind(), function.unbind()));
        }
        Ok(Some(Arc::new(Custom { ordered, exact })))
    }

    /// First an entry of exactly the type of the value, then the first entry
    /// (in the order of the mapping) for which `isinstance` is true. An error
    /// of the `isinstance` check (a key that is not a class) is the caller's.
    fn find<'py>(
        &self,
        py: Python<'py>,
        value: &Bound<'py, PyAny>,
    ) -> PyResult<Option<&Py<PyAny>>> {
        let ty = value.get_type();
        if let Some(index) = self.exact.get(&(ty.as_ptr() as usize)) {
            return Ok(Some(&self.ordered[*index].1));
        }
        for (candidate, function) in &self.ordered {
            if value.is_instance(candidate.bind(py))? {
                return Ok(Some(function));
            }
        }
        Ok(None)
    }
}

// --- the options of one call ---

pub enum Filter {
    None,
    Set(HashSet<String>),
}

impl Filter {
    /// The names of an `exclude`. A set, frozenset, list, tuple or dict of
    /// strings; anything else (a string, bytes, an iterator, a container
    /// that only has `in`) and a name that is not a string are refused.
    pub fn from_py(errors: &Errors, container: Option<&Bound<'_, PyAny>>) -> PyResult<Filter> {
        let Some(container) = container else {
            return Ok(Filter::None);
        };
        if container.is_none() {
            return Ok(Filter::None);
        }
        let py = container.py();
        let refuse = |what: &str| {
            errors.invalid_model_with_hint(
                py,
                &format!("exclude {what}"),
                "pass a set of names, for example {'a', 'b'}",
            )
        };
        let known = container.is_instance_of::<PySet>()
            || container.is_instance_of::<PyFrozenSet>()
            || container.is_instance_of::<PyList>()
            || container.is_instance_of::<PyTuple>()
            || container.is_instance_of::<PyDict>();
        if !known {
            let kind = container.get_type().name()?;
            return Err(refuse(&format!(
                "must be a set, frozenset, list, tuple or dict of names, got {kind}"
            )));
        }
        let mut names = HashSet::new();
        for item in container.try_iter()? {
            let item = item?;
            let Ok(name) = item.downcast::<PyString>() else {
                let kind = item.get_type().name()?;
                return Err(refuse(&format!(
                    "holds a name that is not a string ({kind})"
                )));
            };
            names.insert(name.to_string_lossy().into_owned());
        }
        Ok(Filter::from_names(names))
    }

    pub fn into_names(self) -> HashSet<String> {
        match self {
            Filter::None => HashSet::new(),
            Filter::Set(names) => names,
        }
    }

    pub fn from_names(names: HashSet<String>) -> Filter {
        if names.is_empty() {
            Filter::None
        } else {
            Filter::Set(names)
        }
    }

    /// `key in container`; an error of a container of the caller is theirs.
    fn contains(&self, _py: Python<'_>, key: &str) -> PyResult<bool> {
        match self {
            Filter::None => Ok(false),
            Filter::Set(names) => Ok(names.contains(key)),
        }
    }
}

/// The pairs of a dict, taken in one step that runs no code of the caller.
/// The iterator of pyo3 panics when the dict changes size during the loop, and
/// the body of a loop over keys runs `str()`, `value` and filters of the
/// caller (or another thread writes while the GIL is released). The copy is
/// ours, nobody else can change it.
fn pairs_of<'py>(
    dict: &Bound<'py, PyDict>,
) -> PyResult<Vec<(Bound<'py, PyAny>, Bound<'py, PyAny>)>> {
    let mut pairs = Vec::with_capacity(dict.len());
    for entry in dict.items().iter() {
        let pair = entry.downcast::<PyTuple>()?;
        pairs.push((pair.get_item(0)?, pair.get_item(1)?));
    }
    Ok(pairs)
}

pub struct Opts {
    pub exclude: Filter,
    pub include: Filter,
    pub custom: Option<Arc<Custom>>,
    pub keep_nulls: bool,
    pub to_db: bool,
}

// --- sinks ---

pub trait Sink<'py> {
    fn scalar(&mut self, value: Bound<'py, PyAny>) -> PyResult<()>;
    /// A value that is kept as the same object in a tree (a datetime, a Binary).
    fn object(&mut self, value: Bound<'py, PyAny>) -> PyResult<()>;
    /// A Decimal128 given by its 16 bytes.
    fn decimal128(&mut self, bid: [u8; 16]) -> PyResult<()>;
    /// The key of the next value; `shared` is its text, when the walk has
    /// it from the plan of a class (a tree can hold it without a copy).
    fn key(&mut self, key: &Bound<'py, PyString>, shared: Option<&Arc<str>>) -> PyResult<()>;
    fn open_map(&mut self, size: usize) -> PyResult<()>;
    fn open_list(&mut self) -> PyResult<()>;
    fn close(&mut self) -> PyResult<()>;
}

enum Container<'py> {
    Dict(Bound<'py, PyDict>),
    List(Bound<'py, PyList>),
}

/// Builds Python dicts and lists.
pub struct PySink<'py> {
    py: Python<'py>,
    stack: Vec<Container<'py>>,
    key: Option<Bound<'py, PyString>>,
    /// the value that was written (None until one is written)
    pub result: Bound<'py, PyAny>,
}

impl<'py> PySink<'py> {
    pub fn new(py: Python<'py>) -> Self {
        PySink {
            py,
            stack: Vec::new(),
            key: None,
            result: py.None().into_bound(py),
        }
    }

    fn put(&mut self, value: Bound<'py, PyAny>) -> PyResult<()> {
        match self.stack.last() {
            None => self.result = value,
            Some(Container::Dict(dict)) => {
                if let Some(key) = self.key.take() {
                    dict.set_item(key, value)?;
                }
            }
            Some(Container::List(list)) => list.append(value)?,
        }
        Ok(())
    }
}

impl<'py> Sink<'py> for PySink<'py> {
    fn scalar(&mut self, value: Bound<'py, PyAny>) -> PyResult<()> {
        self.put(value)
    }

    fn object(&mut self, value: Bound<'py, PyAny>) -> PyResult<()> {
        self.put(value)
    }

    fn decimal128(&mut self, bid: [u8; 16]) -> PyResult<()> {
        let made =
            decimal128_class(self.py)?.call_method1("from_bid", (PyBytes::new(self.py, &bid),))?;
        self.put(made)
    }

    fn key(&mut self, key: &Bound<'py, PyString>, _shared: Option<&Arc<str>>) -> PyResult<()> {
        self.key = Some(key.clone());
        Ok(())
    }

    fn open_map(&mut self, _size: usize) -> PyResult<()> {
        let dict = PyDict::new(self.py);
        self.put(dict.clone().into_any())?;
        self.stack.push(Container::Dict(dict));
        Ok(())
    }

    fn open_list(&mut self) -> PyResult<()> {
        let list = PyList::empty(self.py);
        self.put(list.clone().into_any())?;
        self.stack.push(Container::List(list));
        Ok(())
    }

    fn close(&mut self) -> PyResult<()> {
        self.stack.pop();
        Ok(())
    }
}

enum Building {
    /// the entries, and the key under which the map goes into its parent
    Map(Vec<(Key, Node)>, Option<Key>),
    List(Vec<Node>, Option<Key>),
}

/// Builds a snapshot tree.
pub struct TreeSink<'py> {
    py: Python<'py>,
    errors: Arc<Errors>,
    stack: Vec<Building>,
    key: Option<Key>,
    /// the tree that was written (null until one is written)
    pub result: Node,
}

impl<'py> TreeSink<'py> {
    pub fn new(py: Python<'py>, errors: Arc<Errors>) -> Self {
        TreeSink {
            py,
            errors,
            stack: Vec::new(),
            key: None,
            result: Node::Null,
        }
    }

    fn put(&mut self, node: Node) {
        match self.stack.last_mut() {
            None => self.result = node,
            Some(Building::Map(entries, _)) => {
                if let Some(key) = self.key.take() {
                    entries.push((key, node));
                }
            }
            Some(Building::List(items, _)) => items.push(node),
        }
    }
}

impl<'py> Sink<'py> for TreeSink<'py> {
    fn scalar(&mut self, value: Bound<'py, PyAny>) -> PyResult<()> {
        let node = node_from_py(self.py, &value, &self.errors)?;
        self.put(node);
        Ok(())
    }

    fn object(&mut self, value: Bound<'py, PyAny>) -> PyResult<()> {
        self.put(Node::Object(value.unbind()));
        Ok(())
    }

    fn decimal128(&mut self, bid: [u8; 16]) -> PyResult<()> {
        self.put(Node::Decimal128(bid));
        Ok(())
    }

    fn key(&mut self, key: &Bound<'py, PyString>, shared: Option<&Arc<str>>) -> PyResult<()> {
        self.key = Some(match shared {
            Some(text) => Key::Text(text.clone()),
            None => Key::from_py(key.as_any())?,
        });
        Ok(())
    }

    fn open_map(&mut self, size: usize) -> PyResult<()> {
        let parent = self.key.take();
        self.stack
            .push(Building::Map(Vec::with_capacity(size), parent));
        Ok(())
    }

    fn open_list(&mut self) -> PyResult<()> {
        let parent = self.key.take();
        self.stack.push(Building::List(Vec::new(), parent));
        Ok(())
    }

    fn close(&mut self) -> PyResult<()> {
        if let Some(building) = self.stack.pop() {
            let (finished, parent) = match building {
                Building::Map(entries, parent) => (Node::Map(entries), parent),
                Building::List(items, parent) => (Node::List(items), parent),
            };
            self.key = parent;
            self.put(finished);
        }
        Ok(())
    }
}

// --- frames ---

/// A key (and its text, when it is shared) and its value.
type Pair<'py> = (Bound<'py, PyString>, Bound<'py, PyAny>, Option<Arc<str>>);
type Keyed<'py> = (Bound<'py, PyString>, Option<Arc<str>>);

/// A set that is being read: its items are encoded one by one into a
/// capture, kept with their stored form, and written when all are there.
struct SetState<'py> {
    iterator: Bound<'py, PyIterator>,
    collected: Vec<(Bound<'py, PyAny>, Node)>,
    /// an item is being encoded into the last capture
    open: bool,
}

enum Items<'py> {
    Map(std::vec::IntoIter<Pair<'py>>),
    Seq(Bound<'py, PyIterator>),
    One(Option<Bound<'py, PyAny>>),
}

struct Frame<'py> {
    items: Items<'py>,
    /// the state of a set (its items are read there, not in `items`)
    set: Option<SetState<'py>>,
    opts: Rc<Opts>,
    /// the sink opened a container for this frame
    closes: bool,
}

enum Next<'py> {
    Entry(Option<Keyed<'py>>, Bound<'py, PyAny>),
    Done,
}

impl<'py> Frame<'py> {
    fn next(&mut self) -> PyResult<Next<'py>> {
        Ok(match &mut self.items {
            Items::Map(pairs) => match pairs.next() {
                Some((key, value, shared)) => Next::Entry(Some((key, shared)), value),
                None => Next::Done,
            },
            Items::Seq(iterator) => match iterator.next() {
                Some(value) => Next::Entry(None, value?),
                None => Next::Done,
            },
            Items::One(slot) => match slot.take() {
                Some(value) => Next::Entry(None, value),
                None => Next::Done,
            },
        })
    }
}

/// Two keys with the same text are an error (the text never shows them). A
/// text that is not valid UTF-8 is compared by its bytes.
fn check_keys(py: Python<'_>, errors: &Errors, pairs: &[Pair<'_>]) -> PyResult<()> {
    let mut seen: HashSet<&str> = HashSet::with_capacity(pairs.len());
    let mut seen_bytes: HashSet<Vec<u8>> = HashSet::new();
    for (key, _, _) in pairs {
        let fresh = match key.to_str() {
            Ok(text) => seen.insert(text),
            Err(_) => {
                let encoded = key.call_method1("encode", ("utf-8", "surrogatepass"))?;
                seen_bytes.insert(encoded.extract::<Vec<u8>>()?)
            }
        };
        if !fresh {
            return Err(errors.invalid_model_with_hint(
                py,
                "Two keys give the same text, a document cannot hold both",
                "Make the keys differ after str(): the keys 1 and '1' give the same text.",
            ));
        }
    }
    Ok(())
}

fn qualified_name(ty: &Bound<'_, PyType>) -> String {
    ty.qualname()
        .map(|name| name.to_string())
        .unwrap_or_default()
}

// --- the walker ---

impl Setup {
    pub fn new(
        py: Python<'_>,
        mut rows: Vec<Row>,
        classes: Classes,
        describe: Py<PyAny>,
        errors: Arc<Errors>,
    ) -> PyResult<Setup> {
        let basic = [
            py.None().bind(py).get_type(),
            py.get_type::<PyBool>(),
            py.get_type::<PyInt>(),
            py.get_type::<PyFloat>(),
            py.get_type::<PyString>(),
        ];
        for row in &mut rows {
            if let Action::Keep(kind) = &mut row.action {
                let ty = row.ty.bind(py);
                *kind = if basic
                    .iter()
                    .any(|known| ty.is_subclass(known).unwrap_or(false))
                {
                    KeepKind::Basic
                } else if ty.is_subclass(&object_id_class(py)?)?
                    || ty.is_subclass(&decimal128_class(py)?)?
                {
                    KeepKind::Bson
                } else {
                    KeepKind::Object
                };
            }
        }
        Ok(Setup {
            rows,
            classes,
            describe,
            errors,
            kinds: PyDict::new(py).unbind(),
            plans: PyDict::new(py).unbind(),
        })
    }

    /// Forget what was learned about one class (its kind and its plan). The
    /// entries of the other classes stay: a plan reads only its own class.
    pub fn forget(&self, py: Python<'_>, ty: &Bound<'_, PyType>) -> PyResult<()> {
        for table in [&self.kinds, &self.plans] {
            let table = table.bind(py);
            if is_heap_type(ty) {
                let id = ty.as_ptr() as usize;
                if table.contains(id)? {
                    table.del_item(id)?;
                }
            } else if table.contains(ty)? {
                table.del_item(ty)?;
            }
        }
        Ok(())
    }

    /// The answer kept for a class, if any.
    fn recall<'py>(
        table: &Bound<'py, PyDict>,
        ty: &Bound<'py, PyType>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        if !is_heap_type(ty) {
            return table.get_item(ty);
        }
        let id = ty.as_ptr() as usize;
        let Some(entry) = table.get_item(id)? else {
            return Ok(None);
        };
        // The entry of a dead class is dropped by the callback of its weak
        // reference while the class is being freed, before its address can
        // go to another class, so an entry found here is the one of `ty`.
        let entry = entry.downcast_into::<PyTuple>()?;
        Ok(Some(entry.get_item(1)?))
    }

    /// Keep an answer for a class, under a weak reference that drops it when
    /// the class dies.
    fn remember(
        &self,
        py: Python<'_>,
        table: &Bound<'_, PyDict>,
        ty: &Bound<'_, PyType>,
        answer: Bound<'_, PyAny>,
    ) -> PyResult<()> {
        if !is_heap_type(ty) {
            return table.set_item(ty, answer);
        }
        let id = ty.as_ptr() as usize;
        let forgetter = Bound::new(
            py,
            Forgetter {
                id,
                kinds: self.kinds.clone_ref(py),
                plans: self.plans.clone_ref(py),
            },
        )?;
        let weak = PyWeakrefReference::new_with(ty, forgetter)?;
        table.set_item(id, PyTuple::new(py, [weak.into_any(), answer])?)?;
        Ok(())
    }

    fn classify(&self, py: Python<'_>, ty: &Bound<'_, PyType>) -> PyResult<Kind> {
        let kinds = self.kinds.bind(py);
        if let Some(code) = Self::recall(kinds, ty)? {
            return Ok(Kind::from_code(code.extract()?));
        }
        let kind = self.decide(py, ty)?;
        self.remember(py, kinds, ty, kind.code().into_pyobject(py)?.into_any())?;
        Ok(kind)
    }

    /// The first row of the table that the type fits decides, then the
    /// rules for documents, models, mappings and iterables.
    fn decide(&self, py: Python<'_>, ty: &Bound<'_, PyType>) -> PyResult<Kind> {
        for (index, row) in self.rows.iter().enumerate() {
            if ty.is_subclass(row.ty.bind(py))? {
                return Ok(Kind::Row(index));
            }
        }
        let classes = &self.classes;
        if ty.is_subclass(classes.document.bind(py))? {
            return Ok(Kind::Document);
        }
        if ty.is_subclass(classes.root_model.bind(py))? {
            return Ok(Kind::RootModel);
        }
        if ty.is_subclass(classes.model.bind(py))? {
            return Ok(Kind::Model);
        }
        if classes.is_dataclass.bind(py).call1((ty,))?.is_truthy()? {
            return Ok(Kind::Model);
        }
        if ty.is_subclass(&py.get_type::<PySet>())?
            || ty.is_subclass(&py.get_type::<PyFrozenSet>())?
        {
            return Ok(Kind::Set);
        }
        if ty.is_subclass(classes.mapping.bind(py))? {
            return Ok(Kind::Mapping);
        }
        if ty.is_subclass(classes.iterable.bind(py))? {
            return Ok(Kind::Iterable);
        }
        Ok(Kind::Unsupported)
    }

    pub fn plan(
        &self,
        py: Python<'_>,
        ty: &Bound<'_, PyType>,
        document: bool,
    ) -> PyResult<Arc<ClassPlan>> {
        let plans = self.plans.bind(py);
        if let Some(known) = Self::recall(plans, ty)? {
            return Ok(known.downcast::<PlanBox>()?.get().0.clone());
        }
        // user code runs here (the class description): nothing is held
        let plan = Arc::new(self.build_plan(py, ty, document)?);
        self.remember(
            py,
            plans,
            ty,
            Bound::new(py, PlanBox(plan.clone()))?.into_any(),
        )?;
        Ok(plan)
    }

    fn build_plan(
        &self,
        py: Python<'_>,
        ty: &Bound<'_, PyType>,
        document: bool,
    ) -> PyResult<ClassPlan> {
        let mut class_id = None;
        let mut encoders = None;
        let mut uses_revision = false;
        let mut revision_key: Arc<str> = Arc::from("_revision_id");
        let mut kinds: HashMap<String, String> = HashMap::new();
        if document {
            counted();
            let described = self.describe.bind(py).call1((ty,))?;
            let described = described.downcast::<PyTuple>()?;
            let id_key = described.get_item(0)?;
            let id_value = described.get_item(1)?;
            if !id_value.is_none() {
                let id_key = id_key.downcast::<PyString>()?.clone();
                class_id = Some((
                    id_key.clone().unbind(),
                    Arc::from(id_key.to_string_lossy().as_ref()),
                    id_value.unbind(),
                ));
            }
            let kinds_of = described.get_item(2)?;
            for (field, kind) in pairs_of(kinds_of.downcast::<PyDict>()?)? {
                kinds.insert(field.extract()?, kind.extract()?);
            }
            encoders = Custom::from_mapping(&described.get_item(3)?)?;
            uses_revision = described.get_item(4)?.is_truthy()?;
            revision_key = Arc::from(
                described
                    .get_item(5)?
                    .downcast::<PyString>()?
                    .to_string_lossy()
                    .as_ref(),
            );
        }
        let described_fields = self.classes.fields.bind(py).call1((ty,))?;
        let mut fields = Vec::new();
        for entry in described_fields.try_iter()? {
            let entry = entry?;
            let entry = entry.downcast::<PyTuple>()?;
            let name = entry.get_item(0)?.downcast::<PyString>()?.clone();
            let alias = entry.get_item(1)?;
            let key = match alias.downcast::<PyString>() {
                Ok(alias) if alias.len()? > 0 => alias.clone(),
                _ => name.clone(),
            };
            let exclude = entry.get_item(2)?.is_truthy()?;
            let link = match kinds.get(name.to_str()?).map(String::as_str) {
                Some("direct") => Link::Direct,
                Some("list") => Link::List,
                Some("back") => Link::Back,
                _ => Link::None,
            };
            fields.push(FieldPlan {
                key_text: Arc::from(key.to_string_lossy().as_ref()),
                name: name.unbind(),
                key: key.unbind(),
                exclude,
                link,
            });
        }
        let mut written: HashSet<&str> = HashSet::new();
        let mut can_collide = false;
        if let Some((_, text, _)) = &class_id {
            written.insert(&**text);
        }
        for field in &fields {
            if !written.insert(&field.key_text) {
                can_collide = true;
            }
        }
        Ok(ClassPlan {
            fields,
            class_id,
            encoders,
            uses_revision,
            revision_key,
            can_collide,
        })
    }

    pub fn plan_of_value(
        &self,
        py: Python<'_>,
        value: &Bound<'_, PyAny>,
    ) -> PyResult<Arc<ClassPlan>> {
        self.plan(py, &value.get_type(), true)
    }

    /// Walk `root` and write it into `sink`.
    pub fn run<'py, S: Sink<'py>>(
        &self,
        py: Python<'py>,
        root: Bound<'py, PyAny>,
        opts: Rc<Opts>,
        sink: &mut S,
    ) -> PyResult<()> {
        let mut walker = Walker {
            setup: self,
            py,
            stack: Vec::new(),
            captures: Vec::new(),
            sink,
        };
        walker.emit(root, &opts)?;
        while let Some(top) = walker.stack.last_mut() {
            if let Some(state) = &mut top.set {
                if state.open {
                    state.open = false;
                    if let Some(capture) = walker.captures.pop() {
                        let done = capture.result;
                        let node = node_from_py(py, &done, &self.errors)?;
                        state.collected.push((done, node));
                    }
                }
                match state.iterator.next() {
                    Some(item) => {
                        state.open = true;
                        let opts = top.opts.clone();
                        walker.captures.push(PySink::new(py));
                        walker.emit(item?, &opts)?;
                    }
                    None => {
                        let collected = std::mem::take(&mut state.collected);
                        walker.stack.pop();
                        walker.out_open_list()?;
                        for value in order::sorted(py, collected)? {
                            walker.out_scalar(value)?;
                        }
                        walker.out_close()?;
                    }
                }
                continue;
            }
            match top.next()? {
                Next::Entry(key, value) => {
                    let opts = top.opts.clone();
                    if let Some((key, shared)) = key {
                        walker.out_key(&key, shared.as_ref())?;
                    }
                    walker.emit(value, &opts)?;
                }
                Next::Done => {
                    if top.closes {
                        walker.out_close()?;
                    }
                    walker.stack.pop();
                }
            }
        }
        Ok(())
    }
}

/// One walk: the frames of the containers that are open and the sink.
struct Walker<'a, 'py, S: Sink<'py>> {
    setup: &'a Setup,
    py: Python<'py>,
    stack: Vec<Frame<'py>>,
    /// where the items of a set go while they are encoded (the last one is
    /// the one in use), before the set is written to the sink
    captures: Vec<PySink<'py>>,
    sink: &'a mut S,
}

/// A key that cannot be an Enum member: its text is `str(key)` at once.
fn plain_key(key: &Bound<'_, PyAny>) -> bool {
    key.is_none()
        || key.is_exact_instance_of::<PyInt>()
        || key.is_exact_instance_of::<PyFloat>()
        || key.is_exact_instance_of::<PyBool>()
        || key.is_exact_instance_of::<PyTuple>()
}

impl<'py, S: Sink<'py>> Walker<'_, 'py, S> {
    fn out_scalar(&mut self, value: Bound<'py, PyAny>) -> PyResult<()> {
        match self.captures.last_mut() {
            Some(capture) => capture.scalar(value),
            None => self.sink.scalar(value),
        }
    }

    fn out_object(&mut self, value: Bound<'py, PyAny>) -> PyResult<()> {
        match self.captures.last_mut() {
            Some(capture) => capture.object(value),
            None => self.sink.object(value),
        }
    }

    fn out_decimal128(&mut self, bid: [u8; 16]) -> PyResult<()> {
        match self.captures.last_mut() {
            Some(capture) => capture.decimal128(bid),
            None => self.sink.decimal128(bid),
        }
    }

    fn out_key(&mut self, key: &Bound<'py, PyString>, shared: Option<&Arc<str>>) -> PyResult<()> {
        match self.captures.last_mut() {
            Some(capture) => capture.key(key, shared),
            None => self.sink.key(key, shared),
        }
    }

    fn out_open_map(&mut self, size: usize) -> PyResult<()> {
        match self.captures.last_mut() {
            Some(capture) => capture.open_map(size),
            None => self.sink.open_map(size),
        }
    }

    fn out_open_list(&mut self) -> PyResult<()> {
        match self.captures.last_mut() {
            Some(capture) => capture.open_list(),
            None => self.sink.open_list(),
        }
    }

    fn out_close(&mut self) -> PyResult<()> {
        match self.captures.last_mut() {
            Some(capture) => capture.close(),
            None => self.sink.close(),
        }
    }

    fn unsupported(&self, ty: &Bound<'py, PyType>) -> PyErr {
        self.setup.errors.invalid_model_with_hint(
            self.py,
            &format!("Cannot encode a value of type {}", qualified_name(ty)),
            "Give the model a bson_encoders entry for the type in its Settings, or store \
             the value as text or a number.",
        )
    }

    fn push(&mut self, frame: Frame<'py>) -> PyResult<()> {
        if self.stack.len() >= MAX_DEPTH {
            return Err(self.setup.errors.too_deep(self.py));
        }
        self.stack.push(frame);
        Ok(())
    }

    fn emit(&mut self, value: Bound<'py, PyAny>, opts: &Rc<Opts>) -> PyResult<()> {
        let py = self.py;
        let setup = self.setup;
        let mut value = value;
        let mut chain = 0usize;
        loop {
            if let Some(custom) = &opts.custom {
                if let Some(function) = custom.find(py, &value)? {
                    counted();
                    let result = function.bind(py).call1((value,))?;
                    return self.out_scalar(result);
                }
            }
            let ty = value.get_type();
            match setup.classify(py, &ty)? {
                Kind::Row(index) => match &setup.rows[index].action {
                    Action::Keep(KeepKind::Object) => return self.out_object(value),
                    Action::Keep(_) => return self.out_scalar(value),
                    Action::Text => {
                        // an Enum member in a text row is the text of its value
                        let text = if value.is_instance(setup.classes.enum_class.bind(py))? {
                            value.getattr("value")?.str()?
                        } else {
                            value.str()?
                        };
                        return self.out_scalar(text.into_any());
                    }
                    Action::Attr(name) => return self.out_scalar(value.getattr(name.bind(py))?),
                    Action::Method(name) => {
                        return self.out_scalar(value.call_method0(name.bind(py))?)
                    }
                    Action::Call(function) => {
                        counted();
                        return self.out_scalar(function.bind(py).call1((value,))?);
                    }
                    Action::Decimal => {
                        return match plain_bid(&value)? {
                            Some(bid) => self.out_decimal128(bid),
                            None => self.out_scalar(encode_decimal(py, &setup.errors, &value)?),
                        };
                    }
                    Action::Date => {
                        let made = setup.classes.datetime.bind(py).call1((
                            value.getattr("year")?,
                            value.getattr("month")?,
                            value.getattr("day")?,
                        ))?;
                        return self.out_scalar(made);
                    }
                    Action::Enum => {
                        chain += 1;
                        if chain + self.stack.len() >= MAX_DEPTH {
                            return Err(setup.errors.too_deep(py));
                        }
                        value = value.getattr("value")?;
                    }
                    Action::Unwrap(name) => {
                        chain += 1;
                        if chain + self.stack.len() >= MAX_DEPTH {
                            return Err(setup.errors.too_deep(py));
                        }
                        value = value.call_method0(name.bind(py))?;
                    }
                },
                Kind::Document => return self.enter_model(value, &ty, true, opts),
                Kind::Model => return self.enter_model(value, &ty, false, opts),
                Kind::RootModel => {
                    let frame = Frame {
                        items: Items::One(Some(value.getattr("root")?)),
                        set: None,
                        opts: opts.clone(),
                        closes: false,
                    };
                    return self.push(frame);
                }
                Kind::Set => {
                    let frame = Frame {
                        items: Items::One(None),
                        set: Some(SetState {
                            iterator: value.try_iter()?,
                            collected: Vec::new(),
                            open: false,
                        }),
                        opts: opts.clone(),
                        closes: false,
                    };
                    return self.push(frame);
                }
                Kind::Mapping => return self.enter_mapping(value, opts),
                Kind::Iterable => {
                    let frame = Frame {
                        items: Items::Seq(value.try_iter()?),
                        set: None,
                        opts: opts.clone(),
                        closes: true,
                    };
                    self.push(frame)?;
                    return self.out_open_list();
                }
                Kind::Unsupported => return Err(self.unsupported(&ty)),
            }
        }
    }

    fn enter_mapping(&mut self, value: Bound<'py, PyAny>, opts: &Rc<Opts>) -> PyResult<()> {
        let py = self.py;
        let enum_class = self.setup.classes.enum_class.bind(py);
        let capacity = value.downcast::<PyDict>().map_or(0, |dict| dict.len());
        let mut pairs: Vec<Pair<'py>> = Vec::with_capacity(capacity);
        let mut checked = false;
        let mut add = |key: Bound<'py, PyAny>, item: Bound<'py, PyAny>| -> PyResult<()> {
            let text = if key.is_exact_instance_of::<PyString>() {
                key.downcast_into::<PyString>()?
            } else {
                checked = true;
                if !plain_key(&key) && key.is_instance(enum_class)? {
                    key.getattr("value")?.str()?
                } else {
                    key.str()?
                }
            };
            pairs.push((text, item, None));
            Ok(())
        };
        if let Ok(dict) = value.downcast::<PyDict>() {
            // the pairs first, with no code of the caller in between: `add`
            // runs `str()` and `value` of the keys, which may change the dict
            for (key, item) in pairs_of(dict)? {
                add(key, item)?;
            }
        } else {
            for entry in value.call_method0("items")?.try_iter()? {
                let entry = entry?;
                let pair = entry.downcast::<PyTuple>()?;
                add(pair.get_item(0)?, pair.get_item(1)?)?;
            }
        }
        if checked {
            check_keys(py, &self.setup.errors, &pairs)?;
        }
        let size = pairs.len();
        let frame = Frame {
            items: Items::Map(pairs.into_iter()),
            set: None,
            opts: opts.clone(),
            closes: true,
        };
        self.push(frame)?;
        self.out_open_map(size)
    }

    fn link_ref(&self, value: Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        if value.is_none() {
            return Ok(value);
        }
        if value.is_instance(self.setup.classes.link.bind(self.py))? {
            value.getattr("ref")
        } else {
            counted();
            value.call_method0("to_ref")
        }
    }

    fn enter_model(
        &mut self,
        value: Bound<'py, PyAny>,
        ty: &Bound<'py, PyType>,
        document: bool,
        opts: &Rc<Opts>,
    ) -> PyResult<()> {
        let py = self.py;
        let plan = self.setup.plan(py, ty, document)?;
        let mut pairs: Vec<Pair<'py>> = Vec::with_capacity(plan.fields.len() + 1);
        if let Some((key, text, id_value)) = &plan.class_id {
            pairs.push((
                key.bind(py).clone(),
                id_value.bind(py).clone(),
                Some(text.clone()),
            ));
        }
        for field in &plan.fields {
            let allowed = if opts.include.contains(py, &field.key_text)? {
                true
            } else if opts.exclude.contains(py, &field.key_text)? {
                false
            } else {
                !field.exclude
            };
            if !allowed || (field.link == Link::Back && opts.to_db) {
                continue;
            }
            let mut item = value.getattr(field.name.bind(py))?;
            if item.is_none() && !opts.keep_nulls {
                continue;
            }
            match field.link {
                Link::Direct => item = self.link_ref(item)?,
                Link::List if !item.is_none() => {
                    let refs = PyList::empty(py);
                    for each in item.try_iter()? {
                        refs.append(self.link_ref(each?)?)?;
                    }
                    item = refs.into_any();
                }
                _ => {}
            }
            pairs.push((
                field.key.bind(py).clone(),
                item,
                Some(field.key_text.clone()),
            ));
        }
        let mut extras = false;
        if let Ok(extra) = value.getattr("__pydantic_extra__") {
            if let Ok(extra) = extra.downcast::<PyDict>() {
                for (name, item) in pairs_of(extra)? {
                    let key = name.str()?;
                    let text = key.to_string_lossy();
                    if opts.include.contains(py, &text)? || !opts.exclude.contains(py, &text)? {
                        if item.is_none() && !opts.keep_nulls {
                            continue;
                        }
                        pairs.push((key, item, None));
                        extras = true;
                    }
                }
            }
        }
        if plan.can_collide || extras {
            check_keys(py, &self.setup.errors, &pairs)?;
        }
        let children = if document {
            Rc::new(Opts {
                exclude: Filter::None,
                include: Filter::None,
                custom: plan.encoders.clone(),
                keep_nulls: opts.keep_nulls,
                to_db: opts.to_db,
            })
        } else {
            opts.clone()
        };
        let size = pairs.len();
        let frame = Frame {
            items: Items::Map(pairs.into_iter()),
            set: None,
            opts: children,
            closes: true,
        };
        self.push(frame)?;
        self.out_open_map(size)
    }
}
