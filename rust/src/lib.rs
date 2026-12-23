//! beanie-core: the encoder, the snapshot, the comparison and the changes
//! (#496), and the decoder (`decode.rs`, not part of #496).
//!
//! - `walk.rs`: the encoder, one walk with two sinks (a dict and a tree)
//! - `node.rs`: the stored form of a value, `Node`, and its comparison
//! - `diff.rs`: the changes between two trees and the paths that differ
//! - `dec128.rs`: Decimal128 both ways
//! - `shared.rs`: the depth limit, the errors, the callback counter
//! - `plan.rs`: the field plan, the stored path of a field reference (#614)

mod dec128;
mod decode;
mod diff;
mod node;
mod order;
mod plan;
mod shared;
mod walk;

use std::collections::HashSet;
use std::rc::Rc;
use std::sync::Arc;

use pyo3::exceptions::{PyKeyError, PyTypeError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple, PyType};

use diff::Mode;
use node::{node_from_py, node_to_py, nodes_equal, Node};
use shared::Errors;
use walk::{Action, Classes, Custom, Filter, KeepKind, Opts, PySink, Row, Setup, TreeSink};

const ID: &str = "_id";

fn row_from(entry: &Bound<'_, PyAny>) -> PyResult<Row> {
    let entry = entry.downcast::<PyTuple>()?;
    let ty = entry.get_item(0)?.downcast_into::<PyType>()?.unbind();
    let code: String = entry.get_item(1)?.extract()?;
    let argument = entry.get_item(2)?;
    let named = |argument: &Bound<'_, PyAny>| -> PyResult<Py<PyString>> {
        Ok(argument.downcast::<PyString>()?.clone().unbind())
    };
    let action = match code.as_str() {
        "keep" => Action::Keep(KeepKind::Basic),
        "text" => Action::Text,
        "attr" => Action::Attr(named(&argument)?),
        "method" => Action::Method(named(&argument)?),
        "call" => Action::Call(argument.unbind()),
        "decimal" => Action::Decimal,
        "date" => Action::Date,
        "enum" => Action::Enum,
        "unwrap" => Action::Unwrap(named(&argument)?),
        other => {
            return Err(PyTypeError::new_err(format!(
                "unknown action '{other}' in the table of the encoder"
            )))
        }
    };
    Ok(Row { ty, action })
}

fn class_of(classes: &Bound<'_, PyDict>, name: &str) -> PyResult<Py<PyAny>> {
    match classes.get_item(name)? {
        Some(class) => Ok(class.unbind()),
        None => Err(PyKeyError::new_err(name.to_string())),
    }
}

fn type_of(classes: &Bound<'_, PyDict>, name: &str) -> PyResult<Py<PyType>> {
    let class = classes
        .get_item(name)?
        .ok_or_else(|| PyKeyError::new_err(name.to_string()))?;
    Ok(class.downcast_into::<PyType>()?.unbind())
}

/// The encoder: the one shared object that the Python side makes once.
#[pyclass(frozen, module = "beanie_core._native")]
struct Encoder {
    setup: Setup,
}

#[pymethods]
impl Encoder {
    /// `rows`: the table of scalars, in order, as (type, action, argument);
    /// `classes`: the classes the module has to know (document, model,
    /// root_model, mapping, enum, link, datetime, is_dataclass, fields);
    /// `describe`: the builder of the description of a Document class.
    #[new]
    #[pyo3(signature = (rows, classes, describe, invalid_model=None, too_deep=None))]
    fn new(
        py: Python<'_>,
        rows: &Bound<'_, PyAny>,
        classes: &Bound<'_, PyDict>,
        describe: Py<PyAny>,
        invalid_model: Option<Py<PyAny>>,
        too_deep: Option<Py<PyAny>>,
    ) -> PyResult<Encoder> {
        let mut table = Vec::new();
        for entry in rows.try_iter()? {
            table.push(row_from(&entry?)?);
        }
        let errors = Arc::new(Errors::new(invalid_model, too_deep));
        let known = Classes {
            document: type_of(classes, "document")?,
            model: type_of(classes, "model")?,
            root_model: type_of(classes, "root_model")?,
            mapping: class_of(classes, "mapping")?,
            iterable: class_of(classes, "iterable")?,
            enum_class: class_of(classes, "enum")?,
            link: class_of(classes, "link")?,
            datetime: class_of(classes, "datetime")?,
            is_dataclass: class_of(classes, "is_dataclass")?,
            fields: class_of(classes, "fields")?,
        };
        let setup = Setup::new(py, table, known, describe, errors)?;
        Ok(Encoder { setup })
    }

    /// Encode any value into what pymongo hands to BSON.
    #[pyo3(signature = (value, custom=None, to_db=false, keep_nulls=true))]
    fn encode<'py>(
        &self,
        value: Bound<'py, PyAny>,
        custom: Option<&Bound<'py, PyAny>>,
        to_db: bool,
        keep_nulls: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = value.py();
        let custom = match custom {
            Some(mapping) => Custom::from_mapping(mapping)?,
            None => None,
        };
        let opts = Rc::new(Opts {
            exclude: Filter::None,
            include: Filter::None,
            custom,
            keep_nulls,
            to_db,
        });
        let mut sink = PySink::new(py);
        self.setup.run(py, value, opts, &mut sink)?;
        Ok(sink.result)
    }

    /// A whole document as a dict for the database.
    #[pyo3(signature = (document, exclude=None, keep_nulls=true))]
    fn dump<'py>(
        &self,
        py: Python<'py>,
        document: Bound<'py, PyAny>,
        exclude: Option<&Bound<'py, PyAny>>,
        keep_nulls: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mut names = Filter::from_py(&self.setup.errors, exclude)?.into_names();
        let mut include = HashSet::new();
        let plan = self.setup.plan_of_value(py, &document)?;
        if plan.uses_revision && !names.contains(&*plan.revision_key) {
            include.insert(plan.revision_key.to_string());
        }
        if document.getattr("id")?.is_none() {
            names.insert(ID.to_string());
        }
        let opts = Rc::new(Opts {
            exclude: Filter::from_names(names),
            include: Filter::from_names(include),
            custom: None,
            keep_nulls,
            to_db: true,
        });
        let mut sink = PySink::new(py);
        self.setup.run(py, document, opts, &mut sink)?;
        Ok(sink.result)
    }

    /// A document as a snapshot: the dump for the database without the
    /// revision.
    fn snapshot(
        &self,
        py: Python<'_>,
        document: Bound<'_, PyAny>,
        keep_nulls: bool,
    ) -> PyResult<Snapshot> {
        let mut names = HashSet::new();
        // a snapshot of a value that is not a document has no revision key
        let revision = match self.setup.plan_of_value(py, &document) {
            Ok(plan) => plan.revision_key.to_string(),
            Err(_) => "_revision_id".to_string(),
        };
        names.insert(revision);
        if document.getattr("id")?.is_none() {
            names.insert(ID.to_string());
        }
        let opts = Rc::new(Opts {
            exclude: Filter::from_names(names),
            include: Filter::None,
            custom: None,
            keep_nulls,
            to_db: true,
        });
        let mut sink = TreeSink::new(py, self.setup.errors.clone());
        self.setup.run(py, document, opts, &mut sink)?;
        Ok(Snapshot { root: sink.result })
    }

    /// Forget what the module knows about one class; the others keep theirs.
    fn forget(&self, py: Python<'_>, cls: &Bound<'_, PyType>) -> PyResult<()> {
        self.setup.forget(py, cls)
    }
}

/// A document kept in stored form for comparison.
#[pyclass(frozen, module = "beanie_core._native")]
struct Snapshot {
    root: Node,
}

fn require_map(py: Python<'_>, value: &Bound<'_, PyAny>) -> PyResult<Snapshot> {
    if !value.is_instance_of::<PyDict>() {
        return Err(PyTypeError::new_err("a snapshot is made from a dict"));
    }
    Ok(Snapshot {
        root: node_from_py(py, value, &shared::shared_errors())?,
    })
}

#[pymethods]
impl Snapshot {
    #[staticmethod]
    fn from_dict(py: Python<'_>, value: &Bound<'_, PyAny>) -> PyResult<Snapshot> {
        require_map(py, value)
    }

    fn to_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        node_to_py(py, &self.root)
    }

    fn equals(&self, py: Python<'_>, other: &Snapshot) -> bool {
        nodes_equal(py, &self.root, &other.root)
    }

    #[pyo3(signature = (new, replace_objects=false, report=false))]
    fn changes<'py>(
        slf: &Bound<'py, Self>,
        new: &Bound<'py, Snapshot>,
        replace_objects: bool,
        report: bool,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = slf.py();
        let answer = PyDict::new(py);
        if slf.is(new) {
            return Ok(answer);
        }
        let (old, new) = (&slf.get().root, &new.get().root);
        let mode = Mode {
            report,
            replace_objects,
        };
        for (path, node) in diff::changes(py, old, new, mode) {
            let value = match node {
                Some(node) => node_to_py(py, node)?,
                None => py.None().into_bound(py),
            };
            answer.set_item(path, value)?;
        }
        Ok(answer)
    }

    /// The names of the top level keys that this snapshot has and `new` has
    /// not, whatever they held, in the order of this snapshot: the keys that
    /// a write has to remove from the stored row.
    fn removed_keys(&self, new: &Snapshot) -> Vec<String> {
        diff::removed_keys(&self.root, &new.root)
    }

    fn differing(
        &self,
        py: Python<'_>,
        new: &Snapshot,
        paths: &Bound<'_, PyAny>,
    ) -> PyResult<Vec<usize>> {
        // the paths stay alive in the list while they are read, no copy
        let mut held = Vec::new();
        for path in paths.try_iter()? {
            held.push(path?.downcast_into::<PyString>()?);
        }
        let mut texts = Vec::with_capacity(held.len());
        for path in &held {
            texts.push(path.to_str()?);
        }
        Ok(diff::differing(py, &self.root, &new.root, texts))
    }

    fn __len__(&self) -> usize {
        match &self.root {
            Node::Map(entries) => entries.len(),
            _ => 0,
        }
    }

    fn __copy__(&self, py: Python<'_>) -> PyResult<Snapshot> {
        let again = node_to_py(py, &self.root)?;
        require_map(py, &again)
    }

    fn __deepcopy__(&self, py: Python<'_>, _memo: &Bound<'_, PyAny>) -> PyResult<Snapshot> {
        self.__copy__(py)
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
        let py = slf.py();
        let maker = slf.get_type().getattr("from_dict")?;
        let state = node_to_py(py, &slf.get().root)?;
        PyTuple::new(py, [maker, PyTuple::new(py, [state])?.into_any()])
    }
}

#[pyfunction]
#[pyo3(text_signature = "(value, /)")]
fn decimal128_to_decimal<'py>(
    py: Python<'py>,
    value: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    dec128::decimal128_to_decimal(py, value)
}

/// The error classes of a snapshot that is made without an encoder
/// (`Snapshot.from_dict`). An encoder keeps the classes it was made with.
#[pyfunction]
#[pyo3(signature = (invalid_model=None, too_deep=None))]
fn set_snapshot_errors(invalid_model: Option<Py<PyAny>>, too_deep: Option<Py<PyAny>>) {
    shared::use_for_snapshots(Arc::new(Errors::new(invalid_model, too_deep)));
}

#[pyfunction]
fn count_callbacks(enabled: bool) {
    shared::set_counting(enabled);
}

#[pyfunction]
fn callback_count() -> u64 {
    shared::callback_count()
}

#[pyfunction]
fn reset_callback_count() {
    shared::reset_callback_count();
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    m.add_class::<Encoder>()?;
    m.add_class::<Snapshot>()?;
    m.add_class::<walk::Forgetter>()?;
    m.add_class::<decode::Decoder>()?;
    plan::register(m)?;
    m.add(
        "DecodeFallback",
        m.py().get_type::<decode::DecodeFallback>(),
    )?;
    m.add_function(wrap_pyfunction!(decimal128_to_decimal, m)?)?;
    m.add_function(wrap_pyfunction!(set_snapshot_errors, m)?)?;
    m.add_function(wrap_pyfunction!(count_callbacks, m)?)?;
    m.add_function(wrap_pyfunction!(callback_count, m)?)?;
    m.add_function(wrap_pyfunction!(reset_callback_count, m)?)?;
    Ok(())
}
