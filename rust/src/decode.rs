//! BSON bytes straight to Python objects, driven by a plan.
//!
//! The default result is exactly what `bson.decode` returns for the same
//! bytes (`bson.ObjectId`, `bson.Decimal128`, a naive UTC `datetime`, a
//! `bson.DBRef` for a `{"$ref", "$id"}` document). Only where the plan
//! says so, a value is built in its final type instead: a Decimal128 as
//! `decimal.Decimal`, an ObjectId as the class the caller supplies. The
//! caller builds the plan from a model, and only marks a place where the
//! validation of that model would make the same conversion anyway.
//!
//! The common types are built here too, exactly as `bson.decode` builds them
//! in its default mode: a Binary of subtype 0 is `bytes`, any other subtype
//! (the UUID subtypes 3 and 4 as well, as the default UUID representation is
//! unspecified) is a `bson.Binary`, a Timestamp a `bson.Timestamp`, a regex a
//! `bson.Regex` and JavaScript code a `bson.Code`. These four classes are
//! passed by the caller and are optional: without them the types fall back,
//! as in a decoder built for an older caller.
//!
//! Anything this decoder does not handle (MinKey, MaxKey, Undefined, Symbol,
//! DBPointer, JavaScript code with a scope, a special Decimal128 where a
//! Decimal is asked for, a DBRef with more keys, a document that is not well
//! formed, a datetime outside Python's range) raises `DecodeFallback`. The
//! caller then decodes that document with `bson.decode`, which also produces
//! the usual errors.

use std::collections::HashMap;

use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyList, PyString, PyTuple};

pyo3::create_exception!(_native, DecodeFallback, PyException);

const MAX_DEPTH: usize = 100;
const MAX_COEFFICIENT: u128 = 9_999_999_999_999_999_999_999_999_999_999_999;

/// What to build at one place of a document.
enum Node {
    /// What `bson.decode` builds.
    Default,
    /// Decimal128 becomes `decimal.Decimal`.
    Decimal,
    /// ObjectId becomes the caller's class.
    ObjectId,
    /// A document with a node per key; keys not listed are `Default`.
    Doc(HashMap<String, Node>),
    /// An array whose elements all follow one node.
    List(Box<Node>),
    /// A document whose values all follow one node.
    Values(Box<Node>),
}

static DEFAULT: Node = Node::Default;

fn fallback(message: &str) -> PyErr {
    DecodeFallback::new_err(message.to_string())
}

fn compile(plan: &Bound<'_, PyAny>) -> PyResult<Node> {
    if plan.is_none() {
        return Ok(Node::Default);
    }
    if let Ok(name) = plan.extract::<String>() {
        return match name.as_str() {
            "d" => Ok(Node::Decimal),
            "o" => Ok(Node::ObjectId),
            other => Err(PyException::new_err(format!("unknown plan {other:?}"))),
        };
    }
    let tuple = plan.downcast::<PyTuple>()?;
    let tag: String = tuple.get_item(0)?.extract()?;
    let arg = tuple.get_item(1)?;
    match tag.as_str() {
        "m" => {
            let mut fields = HashMap::new();
            for (key, value) in arg.downcast::<PyDict>()?.iter() {
                fields.insert(key.extract::<String>()?, compile(&value)?);
            }
            Ok(Node::Doc(fields))
        }
        "l" => Ok(Node::List(Box::new(compile(&arg)?))),
        "v" => Ok(Node::Values(Box::new(compile(&arg)?))),
        other => Err(PyException::new_err(format!("unknown plan tag {other:?}"))),
    }
}

struct Reader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> Reader<'a> {
    fn take(&mut self, n: usize) -> PyResult<&'a [u8]> {
        let slice = self
            .data
            .get(self.pos..)
            .and_then(|rest| rest.get(..n))
            .ok_or_else(|| fallback("truncated"))?;
        self.pos += n;
        Ok(slice)
    }
    fn byte(&mut self) -> PyResult<u8> {
        Ok(self.take(1)?[0])
    }
    fn i32(&mut self) -> PyResult<i32> {
        Ok(i32::from_le_bytes(self.take(4)?.try_into().unwrap()))
    }
    fn i64(&mut self) -> PyResult<i64> {
        Ok(i64::from_le_bytes(self.take(8)?.try_into().unwrap()))
    }
    fn cstring(&mut self) -> PyResult<&'a str> {
        let rest = &self.data[self.pos..];
        let len = rest
            .iter()
            .position(|b| *b == 0)
            .ok_or_else(|| fallback("key"))?;
        let text = std::str::from_utf8(&rest[..len]).map_err(|_| fallback("utf8 key"))?;
        self.pos += len + 1;
        Ok(text)
    }
    /// The end offset of the document or array that starts here.
    fn container_end(&mut self) -> PyResult<usize> {
        let start = self.pos;
        let length = self.i32()?;
        if length < 5 {
            return Err(fallback("document length"));
        }
        // `start` is inside the data (the length was just read from it)
        if length as usize > self.data.len() - start {
            return Err(fallback("truncated"));
        }
        Ok(start + length as usize)
    }
}

/// Days since 1970-01-01 to (year, month, day), proleptic Gregorian.
fn civil_from_days(days: i64) -> (i64, i64, i64) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let year = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    (year + i64::from(month <= 2), month, day)
}

/// The classes the decoder builds values with.
struct Classes {
    /// `bson.ObjectId`, what `bson.decode` builds.
    object_id: Py<PyAny>,
    /// The class a plan asks for (`BeanieObjectId`).
    typed_object_id: Py<PyAny>,
    /// `decimal.Decimal`.
    decimal: Py<PyAny>,
    /// `bson.Decimal128.from_bid`.
    decimal128_from_bid: Py<PyAny>,
    datetime: Py<PyAny>,
    dbref: Py<PyAny>,
    /// `bson.Int64`: what `bson.decode` builds for a BSON int64.
    int64: Py<PyAny>,
    /// `bson.Binary`, `bson.Timestamp`, `bson.Regex` and `bson.Code`. They
    /// are optional: a type whose class was not given goes to the fallback.
    binary: Option<Py<PyAny>>,
    timestamp: Option<Py<PyAny>>,
    regex: Option<Py<PyAny>>,
    code: Option<Py<PyAny>>,
}

/// The class of a type that is decoded here only when the caller gave it.
fn optional<'a, 'py>(
    py: Python<'py>,
    class: &'a Option<Py<PyAny>>,
    what: &str,
) -> PyResult<&'a Bound<'py, PyAny>> {
    match class {
        Some(found) => Ok(found.bind(py)),
        None => Err(fallback(what)),
    }
}

/// The text of a BSON string (length, bytes, terminator) at the reader.
fn read_string<'a>(reader: &mut Reader<'a>) -> PyResult<&'a str> {
    let len = reader.i32()?;
    if len < 1 {
        return Err(fallback("string length"));
    }
    let raw = reader.take(len as usize)?;
    if raw[raw.len() - 1] != 0 {
        return Err(fallback("string terminator"));
    }
    std::str::from_utf8(&raw[..raw.len() - 1]).map_err(|_| fallback("utf8"))
}

fn decimal_from_bid<'py>(
    py: Python<'py>,
    classes: &Classes,
    bid: &[u8],
) -> PyResult<Bound<'py, PyAny>> {
    let low = u64::from_le_bytes(bid[..8].try_into().unwrap());
    let high = u64::from_le_bytes(bid[8..].try_into().unwrap());
    // 11 in the two bits after the sign means NaN, infinity or the big
    // coefficient form: left to bson.
    if (high >> 61) & 3 == 3 {
        return Err(fallback("special Decimal128"));
    }
    let negative = high >> 63 != 0;
    let exponent = ((high >> 49) & 0x3fff) as i64 - 6176;
    let coefficient = (u128::from(high & 0x0001_ffff_ffff_ffff) << 64) | u128::from(low);
    if coefficient > MAX_COEFFICIENT {
        return Err(fallback("non canonical Decimal128"));
    }
    let text = format!(
        "{}{}E{}",
        if negative { "-" } else { "" },
        coefficient,
        exponent
    );
    classes.decimal.bind(py).call1((PyString::new(py, &text),))
}

fn decode_value<'py>(
    py: Python<'py>,
    reader: &mut Reader<'_>,
    kind: u8,
    node: &Node,
    classes: &Classes,
    depth: usize,
) -> PyResult<Bound<'py, PyAny>> {
    if depth > MAX_DEPTH {
        return Err(fallback("too deep"));
    }
    Ok(match kind {
        0x01 => {
            PyFloat::new(py, f64::from_le_bytes(reader.take(8)?.try_into().unwrap())).into_any()
        }
        0x02 => PyString::new(py, read_string(reader)?).into_any(),
        0x03 => decode_document(py, reader, node, classes, depth + 1)?,
        0x04 => {
            let end = reader.container_end()?;
            let element_node = match node {
                Node::List(inner) => &**inner,
                _ => &DEFAULT,
            };
            let list = PyList::empty(py);
            while reader.pos + 1 < end {
                let element = reader.byte()?;
                reader.cstring()?;
                list.append(decode_value(
                    py,
                    reader,
                    element,
                    element_node,
                    classes,
                    depth + 1,
                )?)?;
            }
            if reader.byte()? != 0 || reader.pos != end {
                return Err(fallback("array end"));
            }
            list.into_any()
        }
        0x05 => {
            let mut length = reader.i32()?;
            let subtype = reader.byte()?;
            if subtype == 2 {
                // the old binary form repeats its length inside
                let inner = reader.i32()?;
                if length < 4 || inner != length - 4 {
                    return Err(fallback("binary subtype 2 length"));
                }
                length = inner;
            }
            if length < 0 {
                return Err(fallback("binary length"));
            }
            let data = PyBytes::new(py, reader.take(length as usize)?);
            if subtype == 0 {
                data.into_any()
            } else {
                optional(py, &classes.binary, "binary class")?.call1((data, subtype))?
            }
        }
        0x07 => {
            let bytes = PyBytes::new(py, reader.take(12)?);
            match node {
                Node::ObjectId => classes.typed_object_id.bind(py).call1((bytes,))?,
                _ => classes.object_id.bind(py).call1((bytes,))?,
            }
        }
        0x08 => match reader.byte()? {
            0 => PyBool::new(py, false).to_owned().into_any(),
            1 => PyBool::new(py, true).to_owned().into_any(),
            _ => return Err(fallback("boolean")),
        },
        0x09 => {
            let millis = reader.i64()?;
            let days = millis.div_euclid(86_400_000);
            let in_day = millis.rem_euclid(86_400_000);
            let (year, month, day) = civil_from_days(days);
            if !(1..=9999).contains(&year) {
                return Err(fallback("datetime out of range"));
            }
            classes.datetime.bind(py).call1((
                year,
                month,
                day,
                in_day / 3_600_000,
                in_day / 60_000 % 60,
                in_day / 1000 % 60,
                in_day % 1000 * 1000,
            ))?
        }
        0x0A => py.None().into_bound(py),
        0x0B => {
            let class = optional(py, &classes.regex, "regex class")?;
            let pattern = reader.cstring()?;
            let flags = reader.cstring()?;
            class.call1((pattern, flags))?
        }
        0x0D => {
            let class = optional(py, &classes.code, "code class")?;
            class.call1((read_string(reader)?,))?
        }
        0x10 => i64::from(reader.i32()?).into_pyobject(py)?.into_any(),
        0x11 => {
            let class = optional(py, &classes.timestamp, "timestamp class")?;
            let increment = u32::from_le_bytes(reader.take(4)?.try_into().unwrap());
            let seconds = u32::from_le_bytes(reader.take(4)?.try_into().unwrap());
            class.call1((seconds, increment))?
        }
        0x12 => classes.int64.bind(py).call1((reader.i64()?,))?,
        0x13 => {
            let bid = reader.take(16)?;
            match node {
                Node::Decimal => decimal_from_bid(py, classes, bid)?,
                _ => classes
                    .decimal128_from_bid
                    .bind(py)
                    .call1((PyBytes::new(py, bid),))?,
            }
        }
        _ => return Err(fallback("BSON type not handled")),
    })
}

fn decode_document<'py>(
    py: Python<'py>,
    reader: &mut Reader<'_>,
    node: &Node,
    classes: &Classes,
    depth: usize,
) -> PyResult<Bound<'py, PyAny>> {
    if depth > MAX_DEPTH {
        return Err(fallback("too deep"));
    }
    let end = reader.container_end()?;
    let dict = PyDict::new(py);
    let mut has_ref = false;
    let mut has_id = false;
    while reader.pos + 1 < end {
        let kind = reader.byte()?;
        let key = reader.cstring()?;
        if key.as_bytes().first() == Some(&b'$') {
            has_ref |= key == "$ref";
            has_id |= key == "$id";
        }
        let child = match node {
            Node::Doc(fields) => fields.get(key).unwrap_or(&DEFAULT),
            Node::Values(inner) => &**inner,
            _ => &DEFAULT,
        };
        let value = decode_value(py, reader, kind, child, classes, depth)?;
        dict.set_item(PyString::new(py, key), value)?;
    }
    if reader.byte()? != 0 || reader.pos != end {
        return Err(fallback("document end"));
    }
    if has_ref || has_id {
        // bson builds a DBRef from a document with $ref and $id (and
        // optionally $db and more); a lone $ref or $id stays a dict. Only
        // the plain two key form is built here.
        if has_ref && has_id && dict.len() == 2 {
            let reference = dict.get_item("$ref")?.unwrap();
            let id = dict.get_item("$id")?.unwrap();
            return classes.dbref.bind(py).call1((reference, id));
        }
        return Err(fallback("DBRef form"));
    }
    Ok(dict.into_any())
}

/// A decoder for one plan. Build it once per model and reuse it.
#[pyclass(module = "beanie_core")]
pub(crate) struct Decoder {
    plan: Node,
    classes: Classes,
}

#[pymethods]
impl Decoder {
    #[new]
    fn new(plan: &Bound<'_, PyAny>, classes: &Bound<'_, PyDict>) -> PyResult<Self> {
        let get = |name: &str| -> PyResult<Py<PyAny>> {
            Ok(classes
                .get_item(name)?
                .ok_or_else(|| PyException::new_err(format!("missing class {name:?}")))?
                .unbind())
        };
        let get_optional = |name: &str| -> PyResult<Option<Py<PyAny>>> {
            Ok(classes.get_item(name)?.map(Bound::unbind))
        };
        Ok(Self {
            plan: compile(plan)?,
            classes: Classes {
                object_id: get("object_id")?,
                typed_object_id: get("typed_object_id")?,
                decimal: get("decimal")?,
                decimal128_from_bid: get("decimal128_from_bid")?,
                datetime: get("datetime")?,
                dbref: get("dbref")?,
                int64: get("int64")?,
                binary: get_optional("binary")?,
                timestamp: get_optional("timestamp")?,
                regex: get_optional("regex")?,
                code: get_optional("code")?,
            },
        })
    }

    /// The BSON bytes of one document as a dict. Raises `DecodeFallback`
    /// when `bson.decode` has to do it.
    fn decode<'py>(&self, py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyAny>> {
        let mut reader = Reader { data, pos: 0 };
        let result = decode_document(py, &mut reader, &self.plan, &self.classes, 0)?;
        if reader.pos != data.len() {
            return Err(fallback("trailing bytes"));
        }
        Ok(result)
    }
}
