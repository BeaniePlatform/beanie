//! The order in which the items of a set are written: a set has no order of
//! its own (it depends on the process), so its encoded items are sorted by
//! one fixed order of the stored values.
//!
//! Two items are compared by `compare_nodes`, which walks both with a stack
//! of its own (no recursion, so no limit of depth other than the one of the
//! encoder). A value that is not a container is turned into a `Key` for the
//! comparison. Only the objects that no rule knows (a DBRef, a Regex ...) are
//! ordered by Python `<`, and an item that `<` cannot order keeps the place
//! the set gave it.

use std::cell::RefCell;
use std::cmp::Ordering;

use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyInt, PyString};

use crate::node::{Key as MapKey, Node};
use crate::shared::{binary_class, datetime_class, utc_class};

/// A whole number as its sign and its magnitude (big endian, no leading
/// zeros, empty for zero), so that every number is compared exactly.
struct Whole {
    negative: bool,
    magnitude: Vec<u8>,
}

/// A number: a whole number (an int of any size) or a float. Numbers are
/// ordered by their exact value; for the same value an int comes first, and
/// among floats a NaN is last and `-0.0` stands before `0.0`.
enum Number {
    Whole(Whole),
    Float(f64),
}

/// What a value that is not a container is for the order.
enum Key {
    Null,
    Bool(bool),
    Number(Number),
    Decimal([u8; 16]),
    /// 0 for a text, 1 for a text that is not valid UTF-8; each by its bytes
    /// (the bytes of UTF-8 are in the order of the code points)
    Text(u8, Vec<u8>),
    Binary(i64, Vec<u8>),
    ObjectId([u8; 12]),
    /// the instant in microseconds since 1970 (a naive datetime as UTC)
    Datetime(i128),
    /// the qualified name of the type of an object that no rule knows
    Other(String),
}

const LIST: u8 = 9;
const MAP: u8 = 10;

/// The place of the group of a value that is not a container.
fn group(key: &Key) -> u8 {
    match key {
        Key::Null => 1,
        Key::Bool(_) => 2,
        Key::Number(_) => 3,
        Key::Decimal(_) => 4,
        Key::Text(..) => 5,
        Key::Binary(..) => 6,
        Key::ObjectId(_) => 7,
        Key::Datetime(_) => 8,
        Key::Other(_) => 11,
    }
}

/// The order of two values that are not containers: two of one group by the
/// rule of the group, two of different groups by the place of their groups.
fn compare_keys(first: &Key, second: &Key) -> Ordering {
    match (first, second) {
        (Key::Null, Key::Null) => Ordering::Equal,
        (Key::Bool(a), Key::Bool(b)) => a.cmp(b),
        (Key::Number(a), Key::Number(b)) => number_order(a, b),
        (Key::Decimal(a), Key::Decimal(b)) => a.cmp(b),
        (Key::Text(kind_a, a), Key::Text(kind_b, b)) => kind_a.cmp(kind_b).then_with(|| a.cmp(b)),
        (Key::Binary(subtype_a, a), Key::Binary(subtype_b, b)) => {
            subtype_a.cmp(subtype_b).then_with(|| a.cmp(b))
        }
        (Key::ObjectId(a), Key::ObjectId(b)) => a.cmp(b),
        (Key::Datetime(a), Key::Datetime(b)) => a.cmp(b),
        (Key::Other(a), Key::Other(b)) => a.cmp(b),
        _ => group(first).cmp(&group(second)),
    }
}

fn type_name(object: &Bound<'_, PyAny>) -> String {
    let ty = object.get_type();
    let name = ty
        .qualname()
        .map(|name| name.to_string())
        .unwrap_or_default();
    let module = ty
        .getattr("__module__")
        .and_then(|module| module.extract::<String>())
        .unwrap_or_default();
    format!("{module}.{name}")
}

/// The instant of a datetime in whole microseconds since 1970, a naive one
/// taken as UTC: exact for every date.
fn microseconds(py: Python<'_>, object: &Bound<'_, PyAny>) -> PyResult<i128> {
    let utc = utc_class(py)?;
    let arguments = PyDict::new(py);
    arguments.set_item("tzinfo", &utc)?;
    let aware = if object.getattr("tzinfo")?.is_none() {
        object.call_method("replace", (), Some(&arguments))?
    } else {
        object.clone()
    };
    let epoch = datetime_class(py)?.call((1970, 1, 1), Some(&arguments))?;
    let delta = aware.call_method1("__sub__", (epoch,))?;
    let days = delta.getattr("days")?.extract::<i128>()?;
    let seconds = delta.getattr("seconds")?.extract::<i128>()?;
    let micro = delta.getattr("microseconds")?.extract::<i128>()?;
    Ok((days * 86_400 + seconds) * 1_000_000 + micro)
}

fn key_of_object(py: Python<'_>, object: &Bound<'_, PyAny>) -> PyResult<Key> {
    if object.is_instance_of::<PyInt>() {
        let length = object.call_method0("bit_length")?.extract::<usize>()? / 8 + 1;
        let magnitude = object
            .call_method0("__abs__")?
            .call_method1("to_bytes", (length, "big"))?;
        return Ok(Key::Number(Number::Whole(Whole {
            negative: object.call_method1("__lt__", (0,))?.is_truthy()?,
            magnitude: trimmed(magnitude.extract()?),
        })));
    }
    if let Ok(text) = object.downcast::<PyString>() {
        let encoded = text.call_method1("encode", ("utf-8", "surrogatepass"))?;
        return Ok(Key::Text(1, encoded.extract()?));
    }
    if object.is_instance(&binary_class(py)?)? {
        let subtype = object.getattr("subtype")?.extract::<i64>()?;
        let bytes = object.downcast::<PyBytes>()?.as_bytes().to_vec();
        return Ok(Key::Binary(subtype, bytes));
    }
    if object.is_instance(&datetime_class(py)?)? {
        return Ok(Key::Datetime(microseconds(py, object)?));
    }
    Ok(Key::Other(type_name(object)))
}

/// The key of a node that is not a container, None for a list or a map.
fn leaf_key(py: Python<'_>, node: &Node) -> PyResult<Option<Key>> {
    Ok(Some(match node {
        Node::Null => Key::Null,
        Node::Bool(value) => Key::Bool(*value),
        Node::Int(value) => Key::Number(Number::Whole(whole_of_int(*value))),
        Node::Float(value) => Key::Number(Number::Float(*value)),
        Node::Str(text) => Key::Text(0, text.as_bytes().to_vec()),
        Node::ObjectId(bytes) => Key::ObjectId(*bytes),
        Node::Decimal128(bytes) => Key::Decimal(*bytes),
        Node::Object(object) => key_of_object(py, object.bind(py))?,
        Node::List(_) | Node::Map(_) => return Ok(None),
    }))
}

/// The place of the group of any node, and its key when it is not a container.
fn rank(py: Python<'_>, node: &Node) -> PyResult<(u8, Option<Key>)> {
    Ok(match leaf_key(py, node)? {
        Some(key) => (group(&key), Some(key)),
        None => (
            if matches!(node, Node::List(_)) {
                LIST
            } else {
                MAP
            },
            None,
        ),
    })
}

/// The pairs of a map in the order of the text of their keys.
fn by_key_text(entries: &[(MapKey, Node)]) -> Vec<&(MapKey, Node)> {
    let mut pairs: Vec<&(MapKey, Node)> = entries.iter().collect();
    pairs.sort_by(|(first, _), (second, _)| first.text().cmp(second.text()));
    pairs
}

/// A container that is being compared: how far it has come.
enum Frame<'a> {
    List(&'a [Node], &'a [Node], usize),
    Map(Vec<&'a (MapKey, Node)>, Vec<&'a (MapKey, Node)>, usize),
}

enum Step<'a> {
    /// two values to compare next
    Pair(&'a Node, &'a Node),
    /// the answer is known
    Decided(Ordering),
    /// all pairs of the container are equal: the answer of the container
    Closed(Ordering),
}

impl<'a> Frame<'a> {
    fn advance(&mut self) -> Step<'a> {
        match self {
            Frame::List(first, second, at) => {
                let place = *at;
                *at += 1;
                match (first.get(place), second.get(place)) {
                    (Some(a), Some(b)) => Step::Pair(a, b),
                    _ => Step::Closed(first.len().cmp(&second.len())),
                }
            }
            Frame::Map(first, second, at) => {
                let place = *at;
                *at += 1;
                match (first.get(place), second.get(place)) {
                    (Some((key_a, a)), Some((key_b, b))) => match key_a.text().cmp(key_b.text()) {
                        Ordering::Equal => Step::Pair(a, b),
                        other => Step::Decided(other),
                    },
                    _ => Step::Closed(Ordering::Equal),
                }
            }
        }
    }
}

/// A pair of values that are not both lists or both maps: by the place of
/// their groups, and for two values of one group by its rule. The cheap cases
/// are answered without a key.
fn compare_values(py: Python<'_>, first: &Node, second: &Node) -> PyResult<Ordering> {
    match (first, second) {
        (Node::Int(a), Node::Int(b)) => return Ok(a.cmp(b)),
        (Node::Str(a), Node::Str(b)) => return Ok(a.as_bytes().cmp(b.as_bytes())),
        _ => {}
    }
    let (rank_first, key_first) = rank(py, first)?;
    let (rank_second, key_second) = rank(py, second)?;
    Ok(rank_first
        .cmp(&rank_second)
        .then_with(|| match (&key_first, &key_second) {
            (Some(a), Some(b)) => compare_keys(a, b),
            _ => Ordering::Equal,
        }))
}

/// The order of two nodes. Lists are compared item by item (a list that is a
/// prefix of another stands first), maps by their number of keys, then pair
/// by pair in the order of the key texts. No recursion: the containers that
/// are being compared are on a stack of this function.
fn compare_nodes(py: Python<'_>, first: &Node, second: &Node) -> PyResult<Ordering> {
    let mut frames: Vec<Frame<'_>> = Vec::new();
    let mut next = Some((first, second));
    loop {
        let (a, b) = match next.take() {
            Some(pair) => pair,
            None => {
                let Some(frame) = frames.last_mut() else {
                    return Ok(Ordering::Equal);
                };
                match frame.advance() {
                    Step::Pair(a, b) => (a, b),
                    Step::Decided(answer) => return Ok(answer),
                    Step::Closed(answer) => {
                        frames.pop();
                        if answer != Ordering::Equal {
                            return Ok(answer);
                        }
                        continue;
                    }
                }
            }
        };
        match (a, b) {
            (Node::List(x), Node::List(y)) => frames.push(Frame::List(x, y, 0)),
            (Node::Map(x), Node::Map(y)) => {
                if x.len() != y.len() {
                    return Ok(x.len().cmp(&y.len()));
                }
                frames.push(Frame::Map(by_key_text(x), by_key_text(y), 0));
            }
            _ => {
                let answer = compare_values(py, a, b)?;
                if answer != Ordering::Equal {
                    return Ok(answer);
                }
            }
        }
    }
}

fn trimmed(mut bytes: Vec<u8>) -> Vec<u8> {
    let zeros = bytes.iter().take_while(|byte| **byte == 0).count();
    bytes.drain(..zeros);
    bytes
}

fn whole_of_int(value: i64) -> Whole {
    Whole {
        negative: value < 0,
        magnitude: trimmed(value.unsigned_abs().to_be_bytes().to_vec()),
    }
}

/// The whole part of a finite float, exactly.
fn whole_of_float(float: f64) -> Whole {
    let bits = float.abs().to_bits();
    let exponent = ((bits >> 52) & 0x7ff) as i32;
    if exponent < 1023 {
        // below 1 in size: the whole part is zero
        return Whole {
            negative: false,
            magnitude: Vec::new(),
        };
    }
    let mantissa = (bits & ((1 << 52) - 1)) | (1 << 52);
    let shift = exponent - 1075;
    let magnitude = if shift >= 0 {
        let mut bytes = trimmed((u128::from(mantissa) << (shift % 8)).to_be_bytes().to_vec());
        bytes.extend(std::iter::repeat_n(0, (shift / 8) as usize));
        bytes
    } else {
        trimmed((mantissa >> (-shift)).to_be_bytes().to_vec())
    };
    Whole {
        negative: float < 0.0,
        magnitude,
    }
}

fn sign_of(whole: &Whole) -> i8 {
    if whole.magnitude.is_empty() {
        0
    } else if whole.negative {
        -1
    } else {
        1
    }
}

fn whole_order(first: &Whole, second: &Whole) -> Ordering {
    sign_of(first).cmp(&sign_of(second)).then_with(|| {
        let by_size = first
            .magnitude
            .len()
            .cmp(&second.magnitude.len())
            .then_with(|| first.magnitude.cmp(&second.magnitude));
        if first.negative {
            by_size.reverse()
        } else {
            by_size
        }
    })
}

/// Two floats: by value, a NaN last, and for the same value `-0.0` first.
fn floats_order(first: f64, second: f64) -> Ordering {
    match (first.is_nan(), second.is_nan()) {
        (true, true) => Ordering::Equal,
        (true, false) => Ordering::Greater,
        (false, true) => Ordering::Less,
        (false, false) => match first.partial_cmp(&second) {
            Some(Ordering::Less) => Ordering::Less,
            Some(Ordering::Greater) => Ordering::Greater,
            _ => second.is_sign_negative().cmp(&first.is_sign_negative()),
        },
    }
}

/// A float against a whole number, exactly; for the same value the whole
/// number stands first.
fn float_against_whole(float: f64, whole: &Whole) -> Ordering {
    if float.is_nan() {
        return Ordering::Greater;
    }
    if float.is_infinite() {
        return if float > 0.0 {
            Ordering::Greater
        } else {
            Ordering::Less
        };
    }
    whole_order(&whole_of_float(float), whole).then_with(|| {
        if float - float.trunc() < 0.0 {
            Ordering::Less
        } else {
            Ordering::Greater
        }
    })
}

fn number_order(first: &Number, second: &Number) -> Ordering {
    match (first, second) {
        (Number::Float(a), Number::Float(b)) => floats_order(*a, *b),
        (Number::Float(a), Number::Whole(b)) => float_against_whole(*a, b),
        (Number::Whole(a), Number::Float(b)) => float_against_whole(*b, a).reverse(),
        (Number::Whole(a), Number::Whole(b)) => whole_order(a, b),
    }
}

/// Is `first < second` for Python, and a real bool? Anything else (not
/// defined, not a bool, an error) is "cannot say".
fn less(first: &Bound<'_, PyAny>, second: &Bound<'_, PyAny>) -> bool {
    match first.rich_compare(second, pyo3::basic::CompareOp::Lt) {
        Ok(answer) if answer.is_instance_of::<PyBool>() => answer.is_truthy().unwrap_or(false),
        _ => false,
    }
}

/// The encoded items of a set, in the order of the stored values. Objects
/// of one type that no rule knows are ordered by `<` where it can say; the
/// others keep the place the set gave them.
pub fn sorted<'py>(
    py: Python<'py>,
    items: Vec<(Bound<'py, PyAny>, Node)>,
) -> PyResult<Vec<Bound<'py, PyAny>>> {
    // the name of the type of an item that is an object no rule knows
    let names = items
        .iter()
        .map(|(_, node)| {
            Ok(match leaf_key(py, node)? {
                Some(Key::Other(name)) => Some(name),
                _ => None,
            })
        })
        .collect::<PyResult<Vec<Option<String>>>>()?;
    let mut keyed: Vec<_> = items.into_iter().zip(names).collect();
    // a comparison that fails gives its error after the sort
    let failure: RefCell<Option<PyErr>> = RefCell::new(None);
    keyed.sort_by(|((_, first), _), ((_, second), _)| {
        compare_nodes(py, first, second).unwrap_or_else(|error| {
            failure.borrow_mut().get_or_insert(error);
            Ordering::Equal
        })
    });
    if let Some(error) = failure.into_inner() {
        return Err(error);
    }
    // objects of the same type stand together now: put each run in order by `<`
    let mut start = 0;
    while start < keyed.len() {
        let mut end = start + 1;
        if let Some(name) = &keyed[start].1 {
            while end < keyed.len() && keyed[end].1.as_ref() == Some(name) {
                end += 1;
            }
            for next in start + 1..end {
                let mut place = next;
                while place > start && less(&keyed[place].0 .0, &keyed[place - 1].0 .0) {
                    keyed.swap(place, place - 1);
                    place -= 1;
                }
            }
        }
        start = end;
    }
    Ok(keyed.into_iter().map(|((encoded, _), _)| encoded).collect())
}
