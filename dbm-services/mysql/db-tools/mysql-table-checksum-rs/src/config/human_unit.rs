use byte_unit::Byte;
use serde::{Deserialize, Serializer};
use std::time::Duration;

pub fn parse_duration(s: &str) -> anyhow::Result<Duration, String> {
    humantime::parse_duration(s).map_err(|e| format!("invalid duration: {e}"))
}

pub fn parse_byte_size(s: &str) -> anyhow::Result<u64, String> {
    Byte::parse_str(s, true)
        .map(|b| b.as_u64())
        .map_err(|e| format!("invalid size: {e}"))
}

pub fn deserialize_byte_size<'de, D>(deserializer: D) -> Result<u64, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let s = String::deserialize(deserializer)?;
    Byte::parse_str(&s, true)
        .map(|b| b.as_u64())
        .map_err(serde::de::Error::custom)
}

pub fn deserialize_duration<'de, D>(deserializer: D) -> Result<Duration, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let s = String::deserialize(deserializer)?;
    humantime::parse_duration(&s).map_err(serde::de::Error::custom)
}

pub fn serialize_duration<S>(d: &Duration, serializer: S) -> Result<S::Ok, S::Error>
where
    S: Serializer,
{
    serializer.serialize_str(&humantime::format_duration(*d).to_string())
}

pub fn serialize_byte_size<S>(size: &u64, serializer: S) -> Result<S::Ok, S::Error>
where
    S: Serializer,
{
    let b = Byte::from_u64(*size);
    serializer.serialize_str(
        &b.get_appropriate_unit(byte_unit::UnitType::Binary)
            .to_string(),
    )
}
