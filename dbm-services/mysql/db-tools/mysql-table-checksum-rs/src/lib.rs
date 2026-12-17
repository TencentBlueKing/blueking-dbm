// 对齐/校验链路里嵌套的 async fn 很深，test profile（未优化）下 rustc 计算 future
// 布局会撞默认的递归上限：`queries overflow the depth limit!`。这里放宽一级。
#![recursion_limit = "256"]

pub mod cancel;
pub mod checksum;
pub mod cli;
pub mod config;
pub mod db;
pub(crate) mod plan;
pub mod reverse_api;
pub(crate) mod snapshot;
pub(crate) mod throttle;
