//! DTS 管控 API 的最小封装。
//!
//! 只读接口（定位同步链路与读取同步状态）：
//! - `find_sources`：按源地址在 DTS 上查候选 `source_name`
//! - `find_task`：用候选 `source_name` + target 地址收敛到唯一的 task
//! - `get_sync_status`：按 task 查当前阶段与位点
//!
//! 控制接口（对齐流程用）：
//! - `stop_task`：暂停 task
//! - `start_task`：启动 task，可带 `until` 位点，追到后 DTS 自行暂停
//!
//! HTTP client 与响应外壳统一放在 `core` 里复用，不要各自新建 client。

mod core;
mod find_sources;
mod find_task;
mod start_task;
mod stop_task;
mod sync_status;

pub use find_sources::find_sources;
pub use find_task::find_task;
pub use start_task::start_task;
pub use stop_task::stop_task;
pub use sync_status::get_sync_status;
