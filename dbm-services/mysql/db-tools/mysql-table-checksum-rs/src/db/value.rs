use anyhow::anyhow;
use serde::{Deserialize, Serialize};
use sqlparser::ast::DataType;

/// 准入类型的单一事实来源（Single Source of Truth）。
///
/// Rust 不支持 enum 子集，无法直接定义"DataType 的一部分变体"。
/// 用 newtype + TryFrom 模拟：TryFrom 的 match 是唯一罗列准入类型的地方，
/// 其他模块通过 `SupportedDataType::try_from(dt)` 判断是否支持，无需重复维护类型列表。
pub struct SupportedDataType(pub DataType);

impl TryFrom<DataType> for SupportedDataType {
    type Error = anyhow::Error;

    fn try_from(dt: DataType) -> anyhow::Result<Self> {
        match &dt {
            DataType::TinyInt(_)
            | DataType::TinyIntUnsigned(_)
            | DataType::SmallInt(_)
            | DataType::SmallIntUnsigned(_)
            | DataType::MediumInt(_)
            | DataType::MediumIntUnsigned(_)
            | DataType::Int(_)
            | DataType::IntUnsigned(_)
            | DataType::BigInt(_)
            | DataType::BigIntUnsigned(_)
            | DataType::Float(_)
            | DataType::FloatUnsigned(_)
            | DataType::Double(_)
            | DataType::DoubleUnsigned(_)
            | DataType::Decimal(_)
            | DataType::DecimalUnsigned(_)
            | DataType::Dec(_)
            | DataType::DecUnsigned(_)
            | DataType::Numeric(_)
            | DataType::Char(_)
            | DataType::Varchar(_)
            | DataType::Enum(_, _)
            | DataType::Binary(_)
            | DataType::Varbinary(_)
            | DataType::Date
            | DataType::Time(_, _)
            | DataType::Datetime(_)
            | DataType::Timestamp(_, _) => Ok(Self(dt)),
            other => Err(anyhow!("unsupported index column type: {}", other)),
        }
    }
}

/// MySQL 列值到 Rust 类型的映射容器。
///
/// sqlx 的 binary protocol 要求读取时 Rust 类型与 MySQL 列类型匹配，
/// 否则 row.get() 会 panic。因此不能统一用 String 读取所有列。
///
/// 映射规则（由 read_row 中的 DataType match 决定）：
/// - signed int (TINYINT ~ BIGINT) → I64
/// - unsigned int → U64
/// - float/double → F64
/// - decimal/char/varchar/enum/date/time/datetime/timestamp → Char (String)
/// - binary/varbinary → Binary (Vec<u8>)
///
/// 同时用于两个场景：
/// 1. 现场 bind 到下一轮 nibble 查询的参数
/// 2. serde_json 序列化后写入 plan 表的 lower_bound/upper_bound，
///    JSON 自带类型标签（如 {"I64": 12345}），反序列化时无需外部上下文即可还原原始类型
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
pub enum MappedValueType {
    I64(i64),
    U64(u64),
    F64(f64),
    Char(String),
    Binary(Vec<u8>),
    Null,
}

impl MappedValueType {
    pub fn is_null(&self) -> bool {
        matches!(self, MappedValueType::Null)
    }
}
