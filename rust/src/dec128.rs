//! Decimal128 both ways.
//!
//! The byte layout is the one of the BSON Decimal128 specification (IEEE 754-2008
//! binary integer decimal, BID): a coefficient of at most 34 digits, the exponent
//! stored with a bias of 6176 and shifted by 49 bits into the high 64 bits, the
//! sign in bit 63, the 16 bytes little endian.
//!
//! The oracle is pymongo: the common case (at most 34 digits, an exponent from
//! -6176 to 6111) is made here and gives the bytes `bson.Decimal128` gives; every
//! other case is handed to `bson.Decimal128` itself, so its clamping, its special
//! values and its errors are the oracle's own.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyTuple};

use crate::shared::{decimal128_class, decimal_class, Errors};

const MAX_DIGITS: usize = 34;
const MIN_EXPONENT: i64 = -6176;
const MAX_EXPONENT: i64 = 6111;
const BIAS: i64 = 6176;

/// The 16 bytes (BID, little endian) of a finite Decimal that needs no
/// clamping, or None when `bson` has to decide. An exact `decimal.Decimal`
/// is read from its text (faster); a subclass is read through its own
/// `as_tuple()`, as `bson` reads it, so a subclass cannot change the number.
pub fn plain_bid(value: &Bound<'_, PyAny>) -> PyResult<Option<[u8; 16]>> {
    if value.get_type().is(&decimal_class(value.py())?) {
        bid_from_text(value)
    } else {
        bid_from_tuple(value)
    }
}

/// The bytes for a sign, a coefficient and an exponent, or None when the
/// coefficient has more than 34 digits or the exponent is out of range.
fn pack(negative: bool, significand: u128, exponent: i64) -> Option<[u8; 16]> {
    if significand >= TEN_POW_34 || !(MIN_EXPONENT..=MAX_EXPONENT).contains(&exponent) {
        return None;
    }
    let biased = (exponent + BIAS) as u64;
    let mut high = (significand >> 64) as u64 | (biased << 49);
    if negative {
        high |= 1 << 63;
    }
    let low = significand as u64;
    let mut bid = [0u8; 16];
    bid[..8].copy_from_slice(&low.to_le_bytes());
    bid[8..].copy_from_slice(&high.to_le_bytes());
    Some(bid)
}

/// One more digit on the right of a coefficient, None when it does not fit
/// in 128 bits (such a number has far more than 34 digits).
fn with_digit(significand: u128, digit: u8) -> Option<u128> {
    significand.checked_mul(10)?.checked_add(u128::from(digit))
}

fn bid_from_tuple(value: &Bound<'_, PyAny>) -> PyResult<Option<[u8; 16]>> {
    let parts = value.call_method0("as_tuple")?;
    let parts = parts.downcast::<PyTuple>()?;
    let exponent = parts.get_item(2)?;
    // "n", "N" and "F" are NaN, sNaN and Infinity
    let Ok(exponent) = exponent.extract::<i64>() else {
        return Ok(None);
    };
    let digits = parts.get_item(1)?;
    let digits = digits.downcast::<PyTuple>()?;
    let mut significand: Option<u128> = Some(0);
    for digit in digits.iter() {
        let digit = digit.extract::<u8>()?;
        significand = significand.and_then(|so_far| with_digit(so_far, digit));
    }
    let negative = parts.get_item(0)?.extract::<u8>()? == 1;
    Ok(significand.and_then(|significand| pack(negative, significand, exponent)))
}

/// The sign, the coefficient and the exponent of the text of an exact
/// Decimal: a sign, digits with at most one point, maybe an exponent
/// ("1.5E+20"). None for anything else ("NaN", "Infinity") or a coefficient
/// that does not fit in 128 bits: `bson` decides those. The exponent
/// saturates, so a huge one is left to the range check of `pack`.
fn parse_text(text: &str) -> Option<(bool, u128, i64)> {
    let (negative, rest) = match text.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, text),
    };
    let mut significand: u128 = 0;
    let mut shift: i64 = 0;
    let mut power: i64 = 0;
    let mut power_negative = false;
    let mut after_point = false;
    let mut in_power = false;
    for byte in rest.bytes() {
        match byte {
            b'0'..=b'9' if in_power => {
                power = power
                    .saturating_mul(10)
                    .saturating_add(i64::from(byte - b'0'));
            }
            b'0'..=b'9' => {
                shift += i64::from(after_point);
                significand = with_digit(significand, byte - b'0')?;
            }
            b'.' => after_point = true,
            b'E' => in_power = true,
            b'-' if in_power => power_negative = true,
            b'+' if in_power => {}
            _ => return None,
        }
    }
    let power = if power_negative { -power } else { power };
    Some((negative, significand, power.saturating_sub(shift)))
}

fn bid_from_text(value: &Bound<'_, PyAny>) -> PyResult<Option<[u8; 16]>> {
    let text = value.str()?;
    let parsed = parse_text(&text.to_cow()?);
    Ok(parsed.and_then(|(negative, significand, exponent)| pack(negative, significand, exponent)))
}

/// What to do about a Decimal that Decimal128 does not take.
const DECIMAL_HINT: &str = "Use a Decimal with at most 34 digits and an exponent from -6176 to \
     6111, or store the number as text.";

/// A `Decimal` as a `bson.Decimal128`. Whatever error `bson` gives (more than
/// 34 digits, an exponent out of range, a NaN with a payload) is an
/// `InvalidModel` that names Decimal128, never the value, and keeps the error
/// of `bson` as its cause. A signaling NaN is refused the same way: `bson`
/// would write it as a quiet NaN without a word.
pub fn encode_decimal<'py>(
    py: Python<'py>,
    errors: &Errors,
    value: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let made = if value.call_method0("is_snan")?.is_truthy()? {
        Err(PyValueError::new_err("a signaling NaN is not stored"))
    } else {
        decimal128_class(py)?.call1((value,))
    };
    made.map_err(|error| {
        let wrapped = errors.invalid_model_with_hint(
            py,
            "Cannot encode a Decimal as Decimal128: bson does not take the value \
             (more than 34 digits, an exponent out of range, a signaling NaN, or a NaN \
             with a payload)",
            DECIMAL_HINT,
        );
        wrapped.set_cause(py, Some(error));
        wrapped
    })
}
const TEN_POW_34: u128 = 10_000_000_000_000_000_000_000_000_000_000_000;

/// The sign, the digits and the exponent of a Decimal128 that is an ordinary
/// finite number (not NaN, not infinity, a coefficient of at most 34
/// digits), or None when `bson` has to decide.
fn plain_parts(value: &Bound<'_, PyAny>) -> PyResult<Option<(u8, Vec<u8>, i64)>> {
    let bid = value.getattr("bid")?;
    let bytes = <[u8; 16]>::try_from(bid.downcast::<PyBytes>()?.as_bytes())
        .map_err(|_| PyValueError::new_err("a Decimal128 is 16 bytes"))?;
    let mut low = [0u8; 8];
    let mut high = [0u8; 8];
    low.copy_from_slice(&bytes[..8]);
    high.copy_from_slice(&bytes[8..]);
    let (low, high) = (u64::from_le_bytes(low), u64::from_le_bytes(high));
    if (high >> 61) & 3 == 3 {
        return Ok(None);
    }
    let coefficient = (u128::from(high & 0x0001_FFFF_FFFF_FFFF) << 64) | u128::from(low);
    if coefficient >= TEN_POW_34 {
        return Ok(None);
    }
    let exponent = ((high >> 49) & 0x3FFF) as i64 - BIAS;
    let mut digits = Vec::with_capacity(MAX_DIGITS);
    let mut rest = coefficient;
    loop {
        digits.push((rest % 10) as u8);
        rest /= 10;
        if rest == 0 {
            break;
        }
    }
    digits.reverse();
    Ok(Some(((high >> 63) as u8, digits, exponent)))
}

/// `Decimal128` to `decimal.Decimal`, the value `to_decimal()` gives; the
/// ordinary case is made here, the rest is left to `bson`. Anything that is
/// not a `Decimal128` comes back as the same object.
pub fn decimal128_to_decimal<'py>(
    py: Python<'py>,
    value: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    if !value.is_instance(&decimal128_class(py)?)? {
        return Ok(value.clone());
    }
    match plain_parts(value)? {
        Some((sign, digits, exponent)) => {
            let parts = PyTuple::new(
                py,
                [
                    sign.into_pyobject(py)?.into_any(),
                    PyTuple::new(py, digits)?.into_any(),
                    exponent.into_pyobject(py)?.into_any(),
                ],
            )?;
            decimal_class(py)?.call1((parts,))
        }
        None => value.call_method0("to_decimal"),
    }
}
