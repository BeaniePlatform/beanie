//! The field plan (#614, design note #568): what the stored path of a field
//! reference is, and what is an error with a hint.
//!
//! Python hands over a plain description of the models (field names, stored
//! names, and the shape of each field), once at `init_beanie`. The plan then
//! answers, for a root class and a list of segments:
//!
//! - `resolve`: the stored path (alias, free keys, positions), whether the
//!   path crossed a link, what the value is, or an error with a hint;
//! - `resolve_key`: a string key of a filter, with the segment `_id` after a
//!   link field turned into `$id`;
//! - `names_at`: the names that can follow (for hints and completion);
//! - `meta_key`: the stored key of one of the meta fields of a class.
//!
//! The logic is plain Rust. `PlanPy` (below the logic) is the thin layer that
//! reads the description from Python and gives the answers back.

use std::collections::HashMap;

use pyo3::create_exception;
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

create_exception!(
    _native,
    PlanError,
    PyValueError,
    "A path that the plan refuses. `args` is (code, message): the code is one \
     of unknown_name, underscore, attr_on_dict, key_on_field, key_needs_dict, \
     no_fields, pos_needs_list, unknown_class."
);

/// What one field holds.
#[derive(Debug, Clone)]
enum Shape {
    /// A number, text, date, enum and so on: nothing can follow.
    Plain,
    /// `Any` or a bare `dict`: free keys and positions follow.
    Any,
    /// A model of the user, embedded.
    Model(String),
    /// `Link[X]`.
    Link(String),
    /// `BackLink[X]`.
    BackLink(String),
    /// A list, set or tuple of a shape. A name goes through it.
    List(Box<Shape>),
    /// `dict[str, X]`: a free key, then the shape.
    Dict(Box<Shape>),
    /// A union of shapes (Optional is already removed by Python).
    Union(Vec<Shape>),
    /// A model with `extra="allow"`: the name that is not declared is a key.
    Free,
}

#[derive(Debug, Clone)]
struct Field {
    name: String,
    stored: String,
    shape: Shape,
}

#[derive(Debug, Clone)]
struct Class {
    name: String,
    extra_allow: bool,
    fields: Vec<Field>,
    by_name: HashMap<String, usize>,
    meta: HashMap<String, String>,
}

/// Where the walk stands.
#[derive(Debug, Clone)]
enum Cursor {
    /// At a model: the next name is one of its fields.
    Model(String),
    /// At the value of a field (or of a key or a position).
    Value(Shape),
}

#[derive(Debug, Clone, PartialEq)]
pub enum Segment {
    Attr(String),
    Key(String),
    Pos(i64),
}

#[derive(Debug)]
pub struct Refusal {
    pub code: &'static str,
    pub message: String,
}

type Walk<T> = Result<T, Refusal>;

fn refuse<T>(code: &'static str, message: String) -> Walk<T> {
    Err(Refusal { code, message })
}

#[derive(Debug)]
pub struct Resolved {
    pub stored_path: String,
    pub is_link: bool,
    /// "model", "list", "dict", "plain", "any" or "free".
    pub kind: &'static str,
    /// The class of the value when it is a model or a link (also through a
    /// list), else None.
    pub model: Option<String>,
    /// How many free keys come before the value: `dict[str, dict[str, X]]` 2.
    pub keys_left: usize,
}

#[derive(Debug, Default)]
pub struct Plan {
    classes: HashMap<String, Class>,
}

fn distance(a: &str, b: &str) -> usize {
    let a: Vec<char> = a.chars().collect();
    let b: Vec<char> = b.chars().collect();
    let mut row: Vec<usize> = (0..=b.len()).collect();
    for (i, left) in a.iter().enumerate() {
        let mut previous = row[0];
        row[0] = i + 1;
        for (j, right) in b.iter().enumerate() {
            let held = row[j + 1];
            let cost = usize::from(left != right);
            row[j + 1] = (row[j] + 1).min(held + 1).min(previous + cost);
            previous = held;
        }
    }
    row[b.len()]
}

fn closest<'a>(name: &str, names: impl Iterator<Item = &'a String>) -> Option<&'a String> {
    let allowed = (name.chars().count() / 3).max(2);
    names
        .map(|candidate| (distance(name, candidate), candidate))
        .filter(|(far, _)| *far <= allowed)
        .min_by_key(|(far, candidate)| (*far, candidate.len()))
        .map(|(_, candidate)| candidate)
}

fn model_of(shape: &Shape) -> Option<(&str, bool)> {
    match shape {
        Shape::Model(name) => Some((name, false)),
        Shape::Link(name) | Shape::BackLink(name) => Some((name, true)),
        Shape::List(inner) => model_of(inner),
        _ => None,
    }
}

fn kind_of(shape: &Shape) -> &'static str {
    match shape {
        Shape::Plain => "plain",
        Shape::Any => "any",
        Shape::Model(_) | Shape::Link(_) | Shape::BackLink(_) => "model",
        Shape::List(inner) => match kind_of(inner) {
            "model" => "model",
            _ => "list",
        },
        Shape::Dict(_) => "dict",
        Shape::Union(_) => "plain",
        Shape::Free => "free",
    }
}

fn keys_left_of(shape: &Shape) -> usize {
    match shape {
        Shape::Dict(inner) => 1 + keys_left_of(inner),
        Shape::List(inner) => keys_left_of(inner),
        _ => 0,
    }
}

impl Plan {
    fn class(&self, name: &str) -> Walk<&Class> {
        match self.classes.get(name) {
            Some(class) => Ok(class),
            None => refuse(
                "unknown_class",
                format!("the plan has no class '{name}': it was not given to init_beanie"),
            ),
        }
    }

    /// The names a person may write after this place: declared names of a
    /// model, nothing for others.
    fn names_of_model(&self, name: &str) -> Vec<String> {
        match self.classes.get(name) {
            Some(class) => class.fields.iter().map(|f| f.name.clone()).collect(),
            None => Vec::new(),
        }
    }

    fn attr(
        &self,
        cursor: &Cursor,
        name: &str,
        path: &mut Vec<String>,
        is_link: &mut bool,
    ) -> Walk<Cursor> {
        match cursor {
            Cursor::Model(class_name) => {
                let class = self.class(class_name)?;
                if name.starts_with('_') {
                    return refuse(
                        "underscore",
                        format!(
                            "'{name}' is not a field of {}: a name that starts with an \
                             underscore is never a field. The meta fields that Beanie stores \
                             itself are reached through the name groups of the class: \
                             {}.beanie_state.deleted_at, {}.beanie_state.revision_id and \
                             {}.beanie_family.class_key; an id is written .id",
                            class.name, class.name, class.name, class.name
                        ),
                    );
                }
                if let Some(&index) = class.by_name.get(name) {
                    let field = &class.fields[index];
                    path.push(field.stored.clone());
                    return Ok(Cursor::Value(field.shape.clone()));
                }
                if class.extra_allow {
                    path.push(name.to_string());
                    return Ok(Cursor::Value(Shape::Free));
                }
                let names: Vec<&String> = class.by_name.keys().collect();
                let hint = match closest(name, names.iter().copied()) {
                    Some(close) => format!(", did you mean '{close}'?"),
                    None => {
                        let mut all: Vec<&str> =
                            class.fields.iter().map(|f| f.name.as_str()).collect();
                        all.sort_unstable();
                        format!(" (fields: {})", all.join(", "))
                    }
                };
                refuse(
                    "unknown_name",
                    format!("no field '{name}' in {}{hint}", class.name),
                )
            }
            Cursor::Value(shape) => match shape {
                Shape::Model(target) => {
                    self.attr(&Cursor::Model(target.clone()), name, path, is_link)
                }
                Shape::Link(target) | Shape::BackLink(target) => {
                    *is_link = true;
                    self.attr(&Cursor::Model(target.clone()), name, path, is_link)
                }
                // a name goes through a list: `windows.x` matches an item
                Shape::List(inner) => {
                    self.attr(&Cursor::Value((**inner).clone()), name, path, is_link)
                }
                Shape::Dict(_) => refuse(
                    "attr_on_dict",
                    format!(
                        "'{name}' is written after a dict: a key of a dict is a subscript, \
                         write ['{name}'] (for example .tags['{name}'])"
                    ),
                ),
                Shape::Any => refuse(
                    "attr_on_dict",
                    format!(
                        "'{name}' is written after a value that has no declared fields (Any \
                         or a plain dict): write ['{name}']"
                    ),
                ),
                Shape::Free => {
                    path.push(name.to_string());
                    Ok(Cursor::Value(Shape::Free))
                }
                Shape::Plain => refuse(
                    "no_fields",
                    format!("'{name}' cannot follow: this value has no fields"),
                ),
                Shape::Union(members) => {
                    let mut first: Option<Refusal> = None;
                    for member in members {
                        let mut trial = path.clone();
                        let mut trial_link = *is_link;
                        match self.attr(
                            &Cursor::Value(member.clone()),
                            name,
                            &mut trial,
                            &mut trial_link,
                        ) {
                            Ok(found) => {
                                *path = trial;
                                *is_link = trial_link;
                                return Ok(found);
                            }
                            Err(refusal) => {
                                if first.is_none() {
                                    first = Some(refusal);
                                }
                            }
                        }
                    }
                    Err(first.unwrap_or(Refusal {
                        code: "no_fields",
                        message: format!("'{name}' cannot follow: this value has no fields"),
                    }))
                }
            },
        }
    }

    fn key(
        &self,
        cursor: &Cursor,
        key: &str,
        path: &mut Vec<String>,
        is_link: &mut bool,
    ) -> Walk<Cursor> {
        match cursor {
            Cursor::Model(class_name) => {
                let class = self.class(class_name)?;
                if let Some(&index) = class.by_name.get(key) {
                    return refuse(
                        "key_on_field",
                        format!(
                            "'{key}' is a field of {}: write it as an attribute, .{} (a \
                             subscript is for the keys of a dict)",
                            class.name, class.fields[index].name
                        ),
                    );
                }
                if class.extra_allow {
                    path.push(key.to_string());
                    return Ok(Cursor::Value(Shape::Free));
                }
                refuse(
                    "unknown_name",
                    format!("no field '{key}' in {}", class.name),
                )
            }
            Cursor::Value(shape) => match shape {
                Shape::Dict(inner) => {
                    path.push(key.to_string());
                    Ok(Cursor::Value((**inner).clone()))
                }
                Shape::Any | Shape::Free => {
                    path.push(key.to_string());
                    Ok(Cursor::Value(shape.clone()))
                }
                Shape::Model(target) => {
                    self.key(&Cursor::Model(target.clone()), key, path, is_link)
                }
                Shape::Link(target) | Shape::BackLink(target) => {
                    *is_link = true;
                    self.key(&Cursor::Model(target.clone()), key, path, is_link)
                }
                Shape::List(_) => refuse(
                    "pos_needs_list",
                    format!(
                        "['{key}'] follows a list: a list takes an integer position, \
                         for example [0]"
                    ),
                ),
                Shape::Plain | Shape::Union(_) => refuse(
                    "key_needs_dict",
                    format!("['{key}'] cannot follow: this value is not a dict"),
                ),
            },
        }
    }

    fn pos(&self, cursor: &Cursor, index: i64, path: &mut Vec<String>) -> Walk<Cursor> {
        match cursor {
            Cursor::Value(Shape::List(inner)) => {
                path.push(index.to_string());
                Ok(Cursor::Value((**inner).clone()))
            }
            Cursor::Value(Shape::Any) | Cursor::Value(Shape::Free) => {
                path.push(index.to_string());
                Ok(cursor.clone())
            }
            _ => refuse(
                "pos_needs_list",
                format!("[{index}] cannot follow: a position is for a list"),
            ),
        }
    }

    pub fn resolve(&self, class_name: &str, segments: &[Segment]) -> Walk<Resolved> {
        self.class(class_name)?;
        let mut cursor = Cursor::Model(class_name.to_string());
        let mut path: Vec<String> = Vec::new();
        let mut is_link = false;
        for segment in segments {
            cursor = match segment {
                Segment::Attr(name) => self.attr(&cursor, name, &mut path, &mut is_link)?,
                Segment::Key(key) => self.key(&cursor, key, &mut path, &mut is_link)?,
                Segment::Pos(index) => self.pos(&cursor, *index, &mut path)?,
            };
        }
        if let Cursor::Value(shape) = &cursor {
            // a field that is a link is a link itself (also in a list)
            if matches!(model_of(shape), Some((_, true))) {
                is_link = true;
            }
        }
        let (kind, model, keys_left) = match &cursor {
            Cursor::Model(name) => ("model", Some(name.clone()), 0),
            Cursor::Value(shape) => (
                kind_of(shape),
                model_of(shape).map(|(name, _)| name.to_string()),
                keys_left_of(shape),
            ),
        };
        Ok(Resolved {
            stored_path: path.join("."),
            is_link,
            kind,
            model,
            keys_left,
        })
    }

    /// The names that can follow after the segments, for completion and
    /// hints: the fields of a model, nothing for a dict or a plain value.
    pub fn names_at(&self, class_name: &str, segments: &[Segment]) -> Walk<Vec<String>> {
        let resolved = self.resolve(class_name, segments)?;
        Ok(match resolved.model {
            Some(model) => self.names_of_model(&model),
            None => Vec::new(),
        })
    }

    pub fn meta_key(&self, class_name: &str, name: &str) -> Walk<String> {
        let class = self.class(class_name)?;
        match class.meta.get(name) {
            Some(key) => Ok(key.clone()),
            None => refuse(
                "unknown_name",
                format!(
                    "{} has no meta field '{name}' (class_id, revision_id, deleted_at)",
                    class.name
                ),
            ),
        }
    }

    /// A string key of a filter. Where the first part is a link field and
    /// the links are not fetched, the segment `_id` right after it is the
    /// `$id` of the reference: only that segment, never
    /// a substring. A part that the plan does not know ends the walk and the
    /// rest stays as written (strings are not checked).
    pub fn resolve_key(&self, class_name: &str, text: &str, fetch_links: bool) -> String {
        if fetch_links || !text.contains("_id") {
            return text.to_string();
        }
        let Some(mut class) = self.classes.get(class_name) else {
            return text.to_string();
        };
        let mut out: Vec<String> = Vec::new();
        let parts: Vec<&str> = text.split('.').collect();
        let mut after_link = false;
        let mut walking = true;
        for part in parts {
            if after_link {
                after_link = false;
                if part == "_id" {
                    out.push("$id".to_string());
                    walking = false;
                    continue;
                }
            }
            out.push(part.to_string());
            if !walking {
                continue;
            }
            // numbers are positions in a list: they do not move the walk
            if part.chars().all(|c| c.is_ascii_digit()) && !part.is_empty() {
                continue;
            }
            let index = class.by_name.get(part).copied();
            let Some(index) = index else {
                walking = false;
                continue;
            };
            let shape = &class.fields[index].shape;
            if matches!(shape, Shape::Link(_) | Shape::BackLink(_))
                || matches!(shape, Shape::List(inner) if matches!(**inner, Shape::Link(_) | Shape::BackLink(_)))
            {
                // the target is not loaded: only the `_id` right after the
                // link is the reference, anything deeper is not walked
                after_link = true;
                walking = false;
                continue;
            }
            match model_of(shape).and_then(|(name, _)| self.classes.get(name)) {
                Some(next) => class = next,
                None => walking = false,
            }
        }
        out.join(".")
    }
}

// ----------------------------------------------------------------- Python

fn text(item: &Bound<'_, PyAny>) -> PyResult<String> {
    item.extract::<String>()
}

fn shape_from(item: &Bound<'_, PyAny>) -> PyResult<Shape> {
    let tuple = item.downcast::<PyTuple>()?;
    let code: String = tuple.get_item(0)?.extract()?;
    let shape = match code.as_str() {
        "plain" => Shape::Plain,
        "any" => Shape::Any,
        "free" => Shape::Free,
        "model" => Shape::Model(text(&tuple.get_item(1)?)?),
        "link" => Shape::Link(text(&tuple.get_item(1)?)?),
        "backlink" => Shape::BackLink(text(&tuple.get_item(1)?)?),
        "list" => Shape::List(Box::new(shape_from(&tuple.get_item(1)?)?)),
        "dict" => Shape::Dict(Box::new(shape_from(&tuple.get_item(1)?)?)),
        "union" => {
            let mut members = Vec::new();
            for member in tuple.get_item(1)?.try_iter()? {
                members.push(shape_from(&member?)?);
            }
            Shape::Union(members)
        }
        other => {
            return Err(PyTypeError::new_err(format!(
                "unknown shape '{other}' in the description of the models"
            )))
        }
    };
    Ok(shape)
}

fn class_from(name: &str, spec: &Bound<'_, PyAny>) -> PyResult<Class> {
    let spec = spec.downcast::<PyDict>()?;
    // the name shown in a message: `name` of the description, else the key
    let name = match spec.get_item("name")? {
        Some(shown) => text(&shown)?,
        None => name.to_string(),
    };
    let extra_allow = match spec.get_item("extra")? {
        Some(value) => value.is_truthy()?,
        None => false,
    };
    let mut fields = Vec::new();
    let mut by_name = HashMap::new();
    if let Some(listed) = spec.get_item("fields")? {
        for entry in listed.try_iter()? {
            let entry = entry?;
            let entry = entry.downcast::<PyTuple>()?;
            let field = Field {
                name: text(&entry.get_item(0)?)?,
                stored: text(&entry.get_item(1)?)?,
                shape: shape_from(&entry.get_item(2)?)?,
            };
            let index = fields.len();
            by_name.insert(field.name.clone(), index);
            by_name.entry(field.stored.clone()).or_insert(index);
            fields.push(field);
        }
    }
    let mut meta = HashMap::new();
    if let Some(table) = spec.get_item("meta")? {
        for (key, value) in table.downcast::<PyDict>()?.iter() {
            meta.insert(text(&key)?, text(&value)?);
        }
    }
    Ok(Class {
        name,
        extra_allow,
        fields,
        by_name,
        meta,
    })
}

fn segments_from(items: &Bound<'_, PyAny>) -> PyResult<Vec<Segment>> {
    let mut out = Vec::new();
    for item in items.try_iter()? {
        let item = item?;
        let pair = item.downcast::<PyTuple>()?;
        let code: String = pair.get_item(0)?.extract()?;
        let value = pair.get_item(1)?;
        out.push(match code.as_str() {
            "attr" => Segment::Attr(text(&value)?),
            "key" => Segment::Key(text(&value)?),
            "pos" => Segment::Pos(value.extract::<i64>()?),
            other => {
                return Err(PyTypeError::new_err(format!(
                    "unknown segment '{other}': use attr, key or pos"
                )))
            }
        });
    }
    Ok(out)
}

fn plan_error(refusal: Refusal) -> PyErr {
    PlanError::new_err((refusal.code, refusal.message))
}

/// The answer of `FieldPlan.resolve`.
#[pyclass(frozen, module = "beanie_core._native")]
pub struct Resolution {
    #[pyo3(get)]
    stored_path: String,
    #[pyo3(get)]
    is_link: bool,
    #[pyo3(get)]
    kind: String,
    #[pyo3(get)]
    model: Option<String>,
    #[pyo3(get)]
    keys_left: usize,
}

#[pymethods]
impl Resolution {
    fn __repr__(&self) -> String {
        format!(
            "Resolution(stored_path={:?}, is_link={}, kind={:?}, model={:?}, keys_left={})",
            self.stored_path, self.is_link, self.kind, self.model, self.keys_left
        )
    }
}

/// The field plan of the models of one `init_beanie` call.
#[pyclass(frozen, module = "beanie_core._native")]
pub struct FieldPlan {
    plan: Plan,
}

#[pymethods]
impl FieldPlan {
    /// `description` is `{class_key: {"name": shown name, "extra": bool, "fields": [(name,
    /// stored, shape)], "meta": {name: key}}}`. A shape is a tuple:
    /// ("plain",), ("any",), ("free",), ("model", key), ("link", key),
    /// ("backlink", key), ("list", shape), ("dict", shape), ("union",
    /// [shapes]).
    #[new]
    fn new(description: &Bound<'_, PyAny>) -> PyResult<Self> {
        let description = description.downcast::<PyDict>()?;
        let mut plan = Plan::default();
        for (key, spec) in description.iter() {
            let name = text(&key)?;
            plan.classes.insert(name.clone(), class_from(&name, &spec)?);
        }
        Ok(FieldPlan { plan })
    }

    /// The stored path and the facts of a reference, or `PlanError`.
    fn resolve(&self, class_key: &str, segments: &Bound<'_, PyAny>) -> PyResult<Resolution> {
        let segments = segments_from(segments)?;
        let resolved = self
            .plan
            .resolve(class_key, &segments)
            .map_err(plan_error)?;
        Ok(Resolution {
            stored_path: resolved.stored_path,
            is_link: resolved.is_link,
            kind: resolved.kind.to_string(),
            model: resolved.model,
            keys_left: resolved.keys_left,
        })
    }

    /// The names that can follow after the segments.
    fn names_at<'py>(
        &self,
        py: Python<'py>,
        class_key: &str,
        segments: &Bound<'_, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let segments = segments_from(segments)?;
        let names = self
            .plan
            .names_at(class_key, &segments)
            .map_err(plan_error)?;
        PyList::new(py, names)
    }

    /// The stored key of `class_id`, `revision_id` or `deleted_at`.
    fn meta_key(&self, class_key: &str, name: &str) -> PyResult<String> {
        self.plan.meta_key(class_key, name).map_err(plan_error)
    }

    /// A string key of a filter, with `_id` after a link field turned into
    /// `$id` when the links are not fetched.
    #[pyo3(signature = (class_key, text, fetch_links=false))]
    fn resolve_key(&self, class_key: &str, text: &str, fetch_links: bool) -> PyResult<String> {
        if !self.plan.classes.contains_key(class_key) {
            return Err(PyKeyError::new_err(class_key.to_string()));
        }
        Ok(self.plan.resolve_key(class_key, text, fetch_links))
    }

    /// Whether the plan knows the class.
    fn has_class(&self, class_key: &str) -> bool {
        self.plan.classes.contains_key(class_key)
    }
}

pub fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<FieldPlan>()?;
    module.add_class::<Resolution>()?;
    module.add("PlanError", module.py().get_type::<PlanError>())?;
    Ok(())
}
