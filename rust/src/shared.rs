//! What every part of the module shares: the depth limit, the errors that
//! the Python side gives to the module, the process wide callback counter
//! and the `bson` classes.

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::GILOnceCell;
use pyo3::types::PyDict;

/// The one number of levels for every walk.
pub const MAX_DEPTH: usize = 900;

static COUNTING: AtomicBool = AtomicBool::new(false);
static CALLBACKS: AtomicU64 = AtomicU64::new(0);

/// Note one call from the module into Python code that is not its own.
pub fn counted() {
    if COUNTING.load(Ordering::Relaxed) {
        CALLBACKS.fetch_add(1, Ordering::Relaxed);
    }
}

pub fn set_counting(enabled: bool) {
    COUNTING.store(enabled, Ordering::Relaxed);
}

pub fn callback_count() -> u64 {
    CALLBACKS.load(Ordering::Relaxed)
}

pub fn reset_callback_count() {
    CALLBACKS.store(0, Ordering::Relaxed);
}

/// The error classes that Beanie gives to the module. Without them the
/// module raises the builtin errors.
pub struct Errors {
    invalid_model: Option<Py<PyAny>>,
    too_deep: Option<Py<PyAny>>,
}

impl Errors {
    pub fn new(invalid_model: Option<Py<PyAny>>, too_deep: Option<Py<PyAny>>) -> Errors {
        Errors {
            invalid_model,
            too_deep,
        }
    }

    fn made(
        py: Python<'_>,
        class: Option<&Py<PyAny>>,
        message: &str,
        hint: &str,
    ) -> Option<PyErr> {
        let class = class?;
        let kwargs = PyDict::new(py);
        if let Err(error) = kwargs.set_item("hint", hint) {
            return Some(error);
        }
        match class.call(py, (message,), Some(&kwargs)) {
            Ok(instance) => Some(PyErr::from_value(instance.into_bound(py))),
            Err(error) => Some(error),
        }
    }

    /// An `InvalidModel` (an unknown type, a Decimal that does not fit, a key
    /// collision, a wrong option) that also says what to do about it.
    pub fn invalid_model_with_hint(&self, py: Python<'_>, message: &str, hint: &str) -> PyErr {
        Errors::made(py, self.invalid_model.as_ref(), message, hint)
            .unwrap_or_else(|| PyValueError::new_err(format!("{message} ({hint})")))
    }

    /// A `NestingTooDeepError`: a value nested too deep.
    pub fn too_deep(&self, py: Python<'_>) -> PyErr {
        let message = "the value is nested too deep to encode, it may contain itself";
        let hint = "Break the cycle (a list, dict or model that contains itself) or store a \
                    shallower structure.";
        Errors::made(py, self.too_deep.as_ref(), message, hint)
            .unwrap_or_else(|| PyRecursionError::new_err(format!("{message} ({hint})")))
    }
}

/// The errors that a snapshot made without an encoder (`Snapshot.from_dict`)
/// raises: set by the Python side, once.
static GIVEN: Mutex<Option<Arc<Errors>>> = Mutex::new(None);

pub fn use_for_snapshots(errors: Arc<Errors>) {
    if let Ok(mut slot) = GIVEN.lock() {
        *slot = Some(errors);
    }
}

pub fn shared_errors() -> Arc<Errors> {
    GIVEN
        .lock()
        .ok()
        .and_then(|slot| slot.clone())
        .unwrap_or_else(|| Arc::new(Errors::new(None, None)))
}
static OBJECT_ID: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static DECIMAL128: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static DECIMAL: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static BINARY: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static DATETIME: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static UTC: GILOnceCell<Py<PyAny>> = GILOnceCell::new();

fn cached<'py>(
    cell: &GILOnceCell<Py<PyAny>>,
    py: Python<'py>,
    module: &str,
    name: &str,
) -> PyResult<Bound<'py, PyAny>> {
    let stored =
        cell.get_or_try_init(py, || py.import(module)?.getattr(name).map(Bound::unbind))?;
    Ok(stored.bind(py).clone())
}

pub fn object_id_class<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
    cached(&OBJECT_ID, py, "bson", "ObjectId")
}

pub fn decimal128_class<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
    cached(&DECIMAL128, py, "bson", "Decimal128")
}

pub fn decimal_class<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
    cached(&DECIMAL, py, "decimal", "Decimal")
}

pub fn binary_class<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
    cached(&BINARY, py, "bson", "Binary")
}

pub fn datetime_class<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
    cached(&DATETIME, py, "datetime", "datetime")
}

/// `datetime.timezone.utc`.
pub fn utc_class<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
    let stored = UTC.get_or_try_init(py, || {
        py.import("datetime")?
            .getattr("timezone")?
            .getattr("utc")
            .map(Bound::unbind)
    })?;
    Ok(stored.bind(py).clone())
}
