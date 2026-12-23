//! The stored form of a value, kept for comparison:
//! `Node` is what a snapshot holds. Every walk over a tree here uses an
//! explicit stack, so the depth of a value never reaches the stack of the
//! thread.

use std::collections::HashMap;
use std::sync::Arc;

use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

use crate::shared::{decimal128_class, object_id_class, Errors, MAX_DEPTH};

/// The key of a map. A text that is valid UTF-8 is kept as text; any other
/// key (not a str, or a str that is not valid UTF-8) is kept as the object
/// that was given, with the text that paths use for it.
pub enum Key {
    Text(Arc<str>),
    Other(Py<PyAny>, Arc<str>),
}

impl Key {
    pub fn text(&self) -> &str {
        match self {
            Key::Text(text) | Key::Other(_, text) => text,
        }
    }

    pub fn same(&self, other: &Key) -> bool {
        match (self, other) {
            (Key::Text(a), Key::Text(b)) => Arc::ptr_eq(a, b) || a == b,
            (Key::Other(a, _), Key::Other(b, _)) => Python::with_gil(|py| {
                let (a, b) = (a.bind(py), b.bind(py));
                a.get_type().is(b.get_type()) && a.eq(b).unwrap_or(false)
            }),
            _ => false,
        }
    }

    pub fn from_py(key: &Bound<'_, PyAny>) -> PyResult<Key> {
        if let Ok(text) = key.downcast::<PyString>() {
            if let Ok(valid) = text.to_str() {
                return Ok(Key::Text(valid.into()));
            }
        }
        let shown = key.str()?.to_string_lossy().into_owned();
        Ok(Key::Other(key.clone().unbind(), Arc::from(shown)))
    }

    pub fn to_py<'py>(&self, py: Python<'py>) -> Bound<'py, PyAny> {
        match self {
            Key::Text(text) => PyString::new(py, text).into_any(),
            Key::Other(object, _) => object.bind(py).clone(),
        }
    }
}

pub enum Node {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(Box<str>),
    ObjectId([u8; 12]),
    Decimal128([u8; 16]),
    /// Any other object (a datetime, a Binary, an `int` subclass such as
    /// `bson.Int64`, an int over 64 bit, a str that is not valid UTF-8 ...):
    /// kept as the same object.
    Object(Py<PyAny>),
    List(Vec<Node>),
    Map(Vec<(Key, Node)>),
}

impl Node {
    pub fn is_null(&self) -> bool {
        matches!(self, Node::Null)
    }

    fn take_children(&mut self, into: &mut Vec<Node>) {
        match self {
            Node::List(items) => into.append(items),
            Node::Map(entries) => into.extend(entries.drain(..).map(|(_, node)| node)),
            _ => {}
        }
    }
}

impl Drop for Node {
    /// Dropping a deep tree must not use the stack of the thread.
    fn drop(&mut self) {
        let mut pending = Vec::new();
        self.take_children(&mut pending);
        while let Some(mut node) = pending.pop() {
            node.take_children(&mut pending);
        }
    }
}

/// The partner of the keys of one map in another map: the key that stands at
/// the same place is taken first, and the table of the other map is made
/// only when a key is not there.
pub struct Counterpart<'a> {
    entries: &'a [(Key, Node)],
    index: Option<Index<'a>>,
}

impl<'a> Counterpart<'a> {
    pub fn in_map(entries: &'a [(Key, Node)]) -> Counterpart<'a> {
        Counterpart {
            entries,
            index: None,
        }
    }

    /// The node under `key`, which stands at `place` in its own map.
    pub fn of(&mut self, place: usize, key: &Key) -> Option<&'a Node> {
        let entries = self.entries;
        if let Some((other, node)) = entries.get(place) {
            if other.same(key) {
                return Some(node);
            }
        }
        self.index
            .get_or_insert_with(|| Index::of(entries))
            .get(key)
    }
}

/// A map with more keys than this gets a table of its text keys when it is
/// searched many times in one comparison.
const TABLE_FROM: usize = 24;

/// The keys of one map, searched by key. A short map is walked; a long one
/// is given a table of its text keys once, so that a search costs the same
/// however long the map is.
pub struct Index<'a> {
    entries: &'a [(Key, Node)],
    table: Option<HashMap<&'a str, usize>>,
}

impl<'a> Index<'a> {
    pub fn of(entries: &'a [(Key, Node)]) -> Index<'a> {
        let table = (entries.len() > TABLE_FROM).then(|| {
            let mut places = HashMap::with_capacity(entries.len());
            for (place, (key, _)) in entries.iter().enumerate() {
                if let Key::Text(text) = key {
                    places.insert(&**text, place);
                }
            }
            places
        });
        Index { entries, table }
    }

    /// The node under `key`.
    fn get(&self, key: &Key) -> Option<&'a Node> {
        if let (Some(table), Key::Text(text)) = (&self.table, key) {
            return table.get(&**text).map(|place| &self.entries[*place].1);
        }
        self.entries
            .iter()
            .find(|(candidate, _)| candidate.same(key))
            .map(|(_, node)| node)
    }
}
// --- from Python ---

enum Build<'py> {
    Map {
        pending: std::vec::IntoIter<(Bound<'py, PyAny>, Bound<'py, PyAny>)>,
        done: Vec<(Key, Node)>,
        key: Option<Key>,
    },
    List {
        pending: std::vec::IntoIter<Bound<'py, PyAny>>,
        done: Vec<Node>,
    },
}

/// The 16 bytes (BID) of a Decimal128, from its public `bid` (#780). The
/// private halves of pymongo are not read.
fn decimal128_bytes(value: &Bound<'_, PyAny>) -> PyResult<[u8; 16]> {
    let bid = value.getattr("bid")?;
    <[u8; 16]>::try_from(bid.downcast::<PyBytes>()?.as_bytes())
        .map_err(|_| pyo3::exceptions::PyValueError::new_err("a Decimal128 is 16 bytes"))
}

fn leaf(py: Python<'_>, value: &Bound<'_, PyAny>) -> PyResult<Option<Node>> {
    if value.is_none() {
        return Ok(Some(Node::Null));
    }
    if value.is_instance_of::<PyBool>() {
        return Ok(Some(Node::Bool(value.is_truthy()?)));
    }
    if value.is_instance_of::<PyInt>() {
        if !value.is_exact_instance_of::<PyInt>() {
            return Ok(Some(Node::Object(value.clone().unbind())));
        }
        return Ok(Some(match value.extract::<i64>() {
            Ok(number) => Node::Int(number),
            Err(_) => Node::Object(value.clone().unbind()),
        }));
    }
    if let Ok(number) = value.downcast::<PyFloat>() {
        return Ok(Some(Node::Float(number.value())));
    }
    if let Ok(text) = value.downcast::<PyString>() {
        return Ok(Some(match text.to_str() {
            Ok(valid) => Node::Str(valid.into()),
            Err(_) => Node::Object(value.clone().unbind()),
        }));
    }
    if value.is_instance_of::<PyDict>() || value.is_instance_of::<PyList>() {
        return Ok(None);
    }
    if value.is_instance_of::<PyTuple>() {
        return Ok(None);
    }
    if value.is_instance(&object_id_class(py)?)? {
        let binary = value.getattr("binary")?;
        let bytes = binary.downcast::<PyBytes>()?.as_bytes();
        if let Ok(array) = <[u8; 12]>::try_from(bytes) {
            return Ok(Some(Node::ObjectId(array)));
        }
    }
    if value.is_instance(&decimal128_class(py)?)? {
        return Ok(Some(Node::Decimal128(decimal128_bytes(value)?)));
    }
    Ok(Some(Node::Object(value.clone().unbind())))
}

fn open<'py>(value: &Bound<'py, PyAny>) -> PyResult<Build<'py>> {
    if let Ok(dict) = value.downcast::<PyDict>() {
        let pending: Vec<_> = dict.iter().collect();
        return Ok(Build::Map {
            done: Vec::with_capacity(pending.len()),
            pending: pending.into_iter(),
            key: None,
        });
    }
    // `leaf` leaves only a dict, a list and a tuple to be opened
    let items: Vec<Bound<'py, PyAny>> = match value.downcast::<PyList>() {
        Ok(list) => list.iter().collect(),
        Err(_) => value.downcast::<PyTuple>()?.iter().collect(),
    };
    Ok(Build::List {
        done: Vec::with_capacity(items.len()),
        pending: items.into_iter(),
    })
}

impl Build<'_> {
    fn finish(self) -> Node {
        match self {
            Build::Map { done, .. } => Node::Map(done),
            Build::List { done, .. } => Node::List(done),
        }
    }

    fn accept(&mut self, node: Node) {
        match self {
            Build::Map { done, key, .. } => {
                if let Some(key) = key.take() {
                    done.push((key, node));
                }
            }
            Build::List { done, .. } => done.push(node),
        }
    }
}

enum Step<'py> {
    Child(Bound<'py, PyAny>),
    Done,
}

/// The stored form of an already encoded Python value (`Snapshot.from_dict`
/// and every scalar the encoder writes into a snapshot).
pub fn node_from_py(py: Python<'_>, root: &Bound<'_, PyAny>, errors: &Errors) -> PyResult<Node> {
    if let Some(node) = leaf(py, root)? {
        return Ok(node);
    }
    let mut stack: Vec<Build<'_>> = vec![open(root)?];
    let mut finished = None;
    while let Some(top) = stack.last_mut() {
        let step = match top {
            Build::Map { pending, key, .. } => match pending.next() {
                Some((entry_key, entry_value)) => {
                    *key = Some(Key::from_py(&entry_key)?);
                    Step::Child(entry_value)
                }
                None => Step::Done,
            },
            Build::List { pending, .. } => match pending.next() {
                Some(value) => Step::Child(value),
                None => Step::Done,
            },
        };
        let node = match step {
            Step::Child(value) => match leaf(py, &value)? {
                Some(node) => node,
                None => {
                    if stack.len() >= MAX_DEPTH {
                        return Err(errors.too_deep(py));
                    }
                    stack.push(open(&value)?);
                    continue;
                }
            },
            Step::Done => {
                let node = stack.pop().map_or(Node::Null, Build::finish);
                if stack.is_empty() {
                    finished = Some(node);
                    break;
                }
                node
            }
        };
        if let Some(parent) = stack.last_mut() {
            parent.accept(node);
        }
    }
    Ok(finished.unwrap_or(Node::Null))
}

// --- to Python ---

enum Out<'a, 'py> {
    Map {
        dict: Bound<'py, PyDict>,
        entries: std::slice::Iter<'a, (Key, Node)>,
    },
    List {
        list: Bound<'py, PyList>,
        items: std::slice::Iter<'a, Node>,
    },
}

impl<'py> Out<'_, 'py> {
    /// The Python container that is being filled.
    fn holder(&self) -> Bound<'py, PyAny> {
        match self {
            Out::Map { dict, .. } => dict.clone().into_any(),
            Out::List { list, .. } => list.clone().into_any(),
        }
    }

    fn add(&self, key: Option<Bound<'py, PyAny>>, value: &Bound<'py, PyAny>) -> PyResult<()> {
        match self {
            Out::Map { dict, .. } => {
                if let Some(key) = key {
                    dict.set_item(key, value)?;
                }
            }
            Out::List { list, .. } => list.append(value)?,
        }
        Ok(())
    }
}

/// A node as a Python value, or as a container that is yet to be filled.
enum Converted<'a, 'py> {
    Value(Bound<'py, PyAny>),
    Open(Out<'a, 'py>),
}

fn convert<'a, 'py>(py: Python<'py>, node: &'a Node) -> PyResult<Converted<'a, 'py>> {
    Ok(Converted::Value(match node {
        Node::Null => py.None().into_bound(py),
        Node::Bool(value) => PyBool::new(py, *value).to_owned().into_any(),
        Node::Int(value) => value.into_pyobject(py)?.into_any(),
        Node::Float(value) => PyFloat::new(py, *value).into_any(),
        Node::Str(text) => PyString::new(py, text).into_any(),
        Node::ObjectId(bytes) => object_id_class(py)?.call1((PyBytes::new(py, bytes),))?,
        Node::Decimal128(bytes) => {
            decimal128_class(py)?.call_method1("from_bid", (PyBytes::new(py, bytes),))?
        }
        Node::Object(object) => object.bind(py).clone(),
        Node::List(items) => {
            return Ok(Converted::Open(Out::List {
                list: PyList::empty(py),
                items: items.iter(),
            }))
        }
        Node::Map(entries) => {
            return Ok(Converted::Open(Out::Map {
                dict: PyDict::new(py),
                entries: entries.iter(),
            }))
        }
    }))
}

enum Next<'a, 'py> {
    Entry(Option<Bound<'py, PyAny>>, &'a Node),
    Done,
}

/// A new Python value (new dicts and lists every time) for a node.
pub fn node_to_py<'py>(py: Python<'py>, root: &Node) -> PyResult<Bound<'py, PyAny>> {
    let first = match convert(py, root)? {
        Converted::Value(value) => return Ok(value),
        Converted::Open(out) => out,
    };
    let result = first.holder();
    let mut stack = vec![first];
    while let Some(top) = stack.last_mut() {
        let next = match top {
            Out::Map { entries, .. } => match entries.next() {
                Some((key, node)) => Next::Entry(Some(key.to_py(py)), node),
                None => Next::Done,
            },
            Out::List { items, .. } => match items.next() {
                Some(node) => Next::Entry(None, node),
                None => Next::Done,
            },
        };
        match next {
            Next::Entry(key, node) => match convert(py, node)? {
                Converted::Value(value) => top.add(key, &value)?,
                Converted::Open(out) => {
                    top.add(key, &out.holder())?;
                    stack.push(out);
                }
            },
            Next::Done => {
                stack.pop();
            }
        }
    }
    Ok(result)
}
// --- comparison ---

/// Two other objects are equal when their types are identical and Python
/// `==` is true; an exception inside `==` counts as different.
fn objects_equal(py: Python<'_>, first: &Py<PyAny>, second: &Py<PyAny>) -> bool {
    let (first, second) = (first.bind(py), second.bind(py));
    if first.is(second) {
        return true;
    }
    if !first.get_type().is(second.get_type()) {
        return false;
    }
    first.eq(second).unwrap_or(false)
}

fn floats_agree(first: f64, second: f64) -> bool {
    match (first.is_nan(), second.is_nan()) {
        (true, true) => true,
        (false, false) => first.to_bits() == second.to_bits(),
        _ => false,
    }
}

/// Two nodes that are not containers: equal by the strict rules, or None
/// when at least one of them is a container.
fn leaves_equal(py: Python<'_>, first: &Node, second: &Node) -> Option<bool> {
    Some(match (first, second) {
        (Node::Null, Node::Null) => true,
        (Node::Bool(x), Node::Bool(y)) => x == y,
        (Node::Int(x), Node::Int(y)) => x == y,
        (Node::Float(x), Node::Float(y)) => floats_agree(*x, *y),
        (Node::Str(x), Node::Str(y)) => x == y,
        (Node::ObjectId(x), Node::ObjectId(y)) => x == y,
        (Node::Decimal128(x), Node::Decimal128(y)) => x == y,
        (Node::Object(x), Node::Object(y)) => objects_equal(py, x, y),
        (Node::List(_) | Node::Map(_), Node::List(_) | Node::Map(_)) => return None,
        _ => false,
    })
}

/// How many levels of containers are compared by plain recursion; deeper
/// pairs go to a queue, so the stack of the thread never holds more than
/// this many frames of the comparison.
const RECURSIVE_LEVELS: usize = 16;

fn compare<'a>(
    py: Python<'_>,
    first: &'a Node,
    second: &'a Node,
    level: usize,
    later: &mut Vec<(&'a Node, &'a Node)>,
) -> bool {
    if let Some(answer) = leaves_equal(py, first, second) {
        return answer;
    }
    if level >= RECURSIVE_LEVELS {
        later.push((first, second));
        return true;
    }
    match (first, second) {
        (Node::List(x), Node::List(y)) => {
            x.len() == y.len()
                && x.iter()
                    .zip(y.iter())
                    .all(|(a, b)| compare(py, a, b, level + 1, later))
        }
        (Node::Map(x), Node::Map(y)) => {
            if x.len() != y.len() {
                return false;
            }
            let mut partner = Counterpart::in_map(y);
            x.iter().enumerate().all(|(place, (key, a))| {
                partner
                    .of(place, key)
                    .is_some_and(|b| compare(py, a, b, level + 1, later))
            })
        }
        _ => false,
    }
}

/// The strict comparison of two nodes: the stored type counts. No
/// allocation for a value of up to 16 levels.
pub fn nodes_equal(py: Python<'_>, first: &Node, second: &Node) -> bool {
    let mut later: Vec<(&Node, &Node)> = Vec::new();
    if !compare(py, first, second, 0, &mut later) {
        return false;
    }
    while let Some((a, b)) = later.pop() {
        if !compare(py, a, b, 0, &mut later) {
            return false;
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    fn int64_class(py: Python<'_>) -> Bound<'_, PyAny> {
        // Subclass of `int` (same inheritance shape as `bson.Int64`) without
        // requiring site-packages on sys.path under `cargo test`.
        py.eval(c"type('Int64', (int,), {})", None, None)
            .expect("define int subclass")
    }

    fn errors() -> Errors {
        Errors::new(None, None)
    }

    #[test]
    fn int64_round_trips_as_int64_not_plain_int() {
        pyo3::prepare_freethreaded_python();
        Python::with_gil(|py| {
            let int64_cls = int64_class(py);
            let errs = errors();
            for raw in [0_i64, 5_i64, -1_i64, 1_i64 << 40] {
                let value = int64_cls.call1((raw,)).expect("construct bson.Int64");
                let node = node_from_py(py, &value, &errs).expect("node_from_py");
                assert!(
                    matches!(node, Node::Object(_)),
                    "Int64({raw}) must be stored as Node::Object, not Node::Int"
                );
                let out = node_to_py(py, &node).expect("node_to_py");
                assert!(
                    out.get_type().is(&int64_cls),
                    "Int64({raw}) must convert back as bson.Int64, got {:?}",
                    out.get_type()
                );
                assert_eq!(out.extract::<i64>().expect("extract i64"), raw);
            }
        });
    }

    #[test]
    fn plain_int_and_bool_keep_their_native_variants() {
        pyo3::prepare_freethreaded_python();
        Python::with_gil(|py| {
            let errs = errors();
            for raw in [0_i64, 5_i64, -42_i64, i64::MAX, i64::MIN] {
                let value = raw.into_pyobject(py).expect("py int").into_any();
                let node = node_from_py(py, &value, &errs).expect("node_from_py");
                assert!(matches!(node, Node::Int(n) if n == raw));
                let out = node_to_py(py, &node).expect("node_to_py");
                assert!(out.is_exact_instance_of::<PyInt>());
                assert_eq!(out.extract::<i64>().expect("extract i64"), raw);
            }

            let flag = PyBool::new(py, true).to_owned().into_any();
            let flag_node = node_from_py(py, &flag, &errs).expect("node_from_py bool");
            assert!(matches!(flag_node, Node::Bool(true)));
            let flag_out = node_to_py(py, &flag_node).expect("node_to_py bool");
            assert!(flag_out.is_exact_instance_of::<PyBool>());

            let huge = (1_i128 << 100)
                .into_pyobject(py)
                .expect("py huge int")
                .into_any();
            let huge_node = node_from_py(py, &huge, &errs).expect("node_from_py huge");
            assert!(matches!(huge_node, Node::Object(_)));
            let huge_out = node_to_py(py, &huge_node).expect("node_to_py huge");
            assert!(huge_out.is_exact_instance_of::<PyInt>());
            assert!(huge_out.eq(&huge).expect("huge equality"));
        });
    }

    #[test]
    fn int64_and_plain_int_compare_not_equal() {
        pyo3::prepare_freethreaded_python();
        Python::with_gil(|py| {
            let int64_cls = int64_class(py);
            let errs = errors();

            let int64_five = node_from_py(
                py,
                &int64_cls.call1((5_i64,)).expect("Int64(5)"),
                &errs,
            )
            .expect("node_from_py Int64(5)");
            let int64_five_again = node_from_py(
                py,
                &int64_cls.call1((5_i64,)).expect("Int64(5)"),
                &errs,
            )
            .expect("node_from_py Int64(5) again");
            let int64_six = node_from_py(
                py,
                &int64_cls.call1((6_i64,)).expect("Int64(6)"),
                &errs,
            )
            .expect("node_from_py Int64(6)");
            let plain_five = node_from_py(
                py,
                &5_i64.into_pyobject(py).expect("5").into_any(),
                &errs,
            )
            .expect("node_from_py 5");
            let int64_one = node_from_py(
                py,
                &int64_cls.call1((1_i64,)).expect("Int64(1)"),
                &errs,
            )
            .expect("node_from_py Int64(1)");
            let bool_true = node_from_py(
                py,
                &PyBool::new(py, true).to_owned().into_any(),
                &errs,
            )
            .expect("node_from_py True");

            assert!(!nodes_equal(py, &int64_five, &plain_five));
            assert!(!nodes_equal(py, &plain_five, &int64_five));
            assert!(nodes_equal(py, &int64_five, &int64_five_again));
            assert!(!nodes_equal(py, &int64_five, &int64_six));
            assert!(!nodes_equal(py, &int64_one, &bool_true));
        });
    }
}
