use anyhow::{Result, anyhow};
use sqlparser::ast::{CreateTable, DataType, Expr, IndexColumn, Statement, TableConstraint};
use sqlparser::dialect::MySqlDialect;
use sqlparser::parser::Parser;
use sqlx::{AssertSqlSafe, Executor, MySql, Row};
use std::collections::HashMap;

#[derive(Clone, Debug)]
pub struct ColumnInfo {
    pub name: String,
    pub data_type: DataType,
    pub nullable: bool,
    pub is_inc: bool,
}

#[derive(Clone)]
pub struct TableWithType {
    pub name: String,
    pub table_type: String,
}

pub async fn show_databases<'e, 'c: 'e, E>(executor: E) -> Result<Vec<String>>
where
    E: 'e + Executor<'c, Database = MySql>,
{
    Ok(sqlx::query_scalar(AssertSqlSafe("SHOW DATABASES"))
        .fetch_all(executor)
        .await?)
}

pub async fn show_full_tables_from<'e, 'c: 'e, E>(
    executor: E,
    db: &str,
) -> Result<Vec<TableWithType>>
where
    E: 'e + Executor<'c, Database = MySql>,
{
    Ok(
        sqlx::query(AssertSqlSafe(format!("SHOW FULL TABLES FROM `{}`", db)))
            .fetch_all(executor)
            .await?
            .iter()
            .map(|r| TableWithType {
                name: r.get(0),
                table_type: r.get(1),
            })
            .collect(),
    )
}

pub async fn parse_create_table<'e, 'c: 'e, E>(
    executor: E,
    db: &str,
    tbl: &str,
) -> Result<CreateTable>
where
    E: 'e + Executor<'c, Database = MySql>,
{
    let sql = show_create_table(executor, db, tbl).await?;
    let sql = strip_partition(&sql);

    let dialect = MySqlDialect {};
    let ast = Parser::parse_sql(&dialect, sql)?;
    let Statement::CreateTable(ct) = ast.into_iter().next().ok_or_else(|| anyhow!("empty sql"))?
    else {
        anyhow::bail!("not a create table statement")
    };

    Ok(ct)
}

async fn show_create_table<'e, 'c: 'e, E>(executor: E, db: &str, tbl: &str) -> Result<String>
where
    E: 'e + Executor<'c, Database = MySql>,
{
    let (_, sql): (String, String) = sqlx::query_as(AssertSqlSafe(format!(
        "SHOW CREATE TABLE `{}`.`{}`",
        db, tbl
    )))
    .fetch_one(executor)
    .await?;
    Ok(sql)
}

// pub async fn table_column_infos(
//     pool: &Pool<MySql>,
//     db: &str,
//     tbl: &str,
// ) -> anyhow::Result<HashMap<String, ColumnInfo>> {
//     let ct = parse_create_table(pool, db, tbl).await?;
//     Ok(table_column_infos_from(&ct))
// }

pub fn table_column_infos_from(ct: &CreateTable) -> HashMap<String, ColumnInfo> {
    ct.columns
        .iter()
        .map(|col| {
            (
                col.name.value.clone(),
                ColumnInfo {
                    name: col.name.value.clone(),
                    data_type: col.data_type.clone(),
                    nullable: !col
                        .options
                        .iter()
                        .any(|opt| matches!(opt.option, sqlparser::ast::ColumnOption::NotNull)),
                    is_inc: col.options.iter().any(|opt| {
                        opt.option
                            .to_string()
                            .eq_ignore_ascii_case("AUTO_INCREMENT")
                    }),
                },
            )
        })
        .collect()
}

pub fn table_index_by_name<'a>(
    ct: &'a CreateTable,
    index_name: &str,
) -> Result<&'a TableConstraint> {
    ct.constraints
        .iter()
        .find(|x| match x {
            TableConstraint::Unique(uc) => uc
                .index_name
                .as_ref()
                .map_or(false, |t| t.value == index_name),
            TableConstraint::PrimaryKey(_) => index_name == "PRIMARY",
            _ => false,
        })
        .ok_or_else(|| anyhow!("index '{}' not found in table constraints", index_name))
}

fn strip_partition(sql: &str) -> &str {
    if let Some(pos) = sql.find("\n/*!50100 PARTITION") {
        return &sql[..pos];
    }
    if let Some(pos) = sql.find("\nPARTITION") {
        return &sql[..pos];
    }
    sql
}

pub fn index_column_info<'a>(
    c: &IndexColumn,
    column_infos: &'a HashMap<String, ColumnInfo>,
) -> Result<&'a ColumnInfo> {
    if let Expr::Identifier(ident) = &c.column.expr {
        column_infos
            .get(&ident.value)
            .ok_or_else(|| anyhow!("column info {} not found", ident.value))
    } else {
        anyhow::bail!("{:?} no valid column expr", c)
    }
}
