# 第三方许可证清单

DBHA v2 的各二进制链接了第三方 Go 模块。本目录按发布包保存这些模块的许可证和 NOTICE 全文，分发时随二进制一同提供。

## 清单一览

| 清单 | 覆盖组件 | 发布包内位置 |
| --- | --- | --- |
| [服务端清单](dbha-server.THIRD_PARTY_LICENSES) | 服务端 6 个二进制 | `bin/dbha-server.THIRD_PARTY_LICENSES` |
| [CLI 清单](dbha-cli.THIRD_PARTY_LICENSES) | `dbha-cli` | `bin/dbha-cli.THIRD_PARTY_LICENSES` |
| [Probe 清单](dbha-probe.THIRD_PARTY_LICENSES) | `dbha-probe`（含 Windows 版） | `bin/dbha-probe.THIRD_PARTY_LICENSES` |

服务端 6 个二进制是 `dbha-admin`、`dbha-analysis`、`dbha-receiver`、`dbha-cli`、`dbha-cluster` 和 `dbha-bwmgr`。
服务端发布包同时带服务端清单和 CLI 清单。Probe 的 Linux 包和 Windows 包带同一份 Probe 清单。

## 更新方式

依赖变更后，在 `dbha-v2` 目录运行生成脚本，一次更新本目录下全部清单：

```bash
python3 scripts/gen_third_party_licenses.py
```

校验现有清单是否与当前依赖一致：

```bash
python3 scripts/gen_third_party_licenses.py --check
```

校验不通过说明依赖已经变化，需要先运行生成脚本再提交。

---

返回：[项目 README](../../README.md)
