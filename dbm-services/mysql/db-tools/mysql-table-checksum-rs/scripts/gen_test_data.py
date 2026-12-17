#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gen_test_data.py —— mysql-table-checksum-rs 测试数据构造器

tcs_db1 / tcs_db2 / tcs_db3 三个库，各 5 档行宽（512B / 1K / 2K / 5K / 10K）主表，
每张 26.7G，合计约 400G；另加 9 张补充小表覆盖索引类型、列类型、行数边界。

所有数据由行号派生，通过服务端 INSERT ... SELECT 生成，不走网络。

用法:
  ./gen_test_data.py -H 127.0.0.1 -P 3306 -u root -p 'pwd'
  ./gen_test_data.py -H 127.0.0.1 -P 3306 -u root -p 'pwd' --max-rows 200000   # 小规模试跑
  ./gen_test_data.py -H 127.0.0.1 -P 3306 -u root -p 'pwd' --phases status
"""

import argparse
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

DBS = ["tcs_db1", "tcs_db2", "tcs_db3"]
AUX_DB = "tcs_db1"
NUM_TBL = "_tcs_num"
NUM_ROWS = 1 << 20          # 1,048,576，数字表行数，同时是单批上限
TOTAL_GB = 400.0
ROW_SIZES = [512, 1024, 2048, 5120, 10240]
SMALL_ROWS = 20000          # 补充小表行数
SMALL_ROW_BYTES = 1024

PAYLOAD = ("LEFT(CONCAT(LPAD({rn},20,'0'), "
           "REPEAT(MD5(CONCAT('{SEED}','#',{rn})), {REPS})), {P})")

COMMON_COLS = ["c_int", "c_dt", "c_dec", "c_str", "c_null"]


def common_exprs():
    """主表里除主键列外的公共列表达式，与 COMMON_COLS 顺序一致。"""
    return [
        "({rn} % 1000000)",
        "DATE_ADD('2020-01-01 00:00:00', INTERVAL ({rn} % 100000000) SECOND)",
        "ROUND({rn} / 7, 4)",
        "CONCAT(ELT(({rn} % 4) + 1, 'v','a,b','中文','t  t'), {rn})",
        "IF({rn} % 5 = 0, NULL, CONCAT('n', {rn}))",
    ]


# ─────────────────────────── mysql 调用 ───────────────────────────

def mysql_run(args, sql):
    if args.dry_run:
        print(sql)
        return ""
    env = dict(os.environ, MYSQL_PWD=args.password)
    cmd = [args.mysql_bin, "-h", args.host, "-P", str(args.port), "-u", args.user,
           "--default-character-set=utf8mb4", "--batch", "--raw"]
    last = ""
    for attempt in range(args.retry):
        proc = subprocess.run(cmd, input=sql.encode("utf-8"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        if proc.returncode == 0:
            return proc.stdout.decode("utf-8", "replace")
        last = proc.stderr.decode("utf-8", "replace")[-3000:]
        retryable = ("1205" in last or "1213" in last or "1040" in last or "2006" in last
                     or "2013" in last)
        if retryable and attempt < args.retry - 1:
            time.sleep(2 * (attempt + 1))
            continue
        break
    raise RuntimeError("mysql 执行失败:\n" + last)


def mysql_scalar(args, sql):
    if args.dry_run:
        return "0"
    env = dict(os.environ, MYSQL_PWD=args.password)
    cmd = [args.mysql_bin, "-h", args.host, "-P", str(args.port), "-u", args.user,
           "--default-character-set=utf8mb4", "--batch", "--raw", "-N"]
    proc = subprocess.run(cmd, input=sql.encode("utf-8"),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    if proc.returncode != 0:
        return ""
    out = proc.stdout.decode("utf-8", "replace").strip()
    return out.splitlines()[0].strip() if out else ""


# ─────────────────────────── 表定义 ───────────────────────────

def tbl(db, name, row, ddl, cols, exprs, gb=0.0, rows=0, pdef=None, no_calib=False):
    return dict(db=db, name=name, row=row, ddl=ddl, cols=cols, exprs=exprs,
                gb=gb, rows=rows, pdef=pdef or
                "VARCHAR({P}) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL",
                no_calib=no_calib, payload_len=0, avg=0)


T1_DDL = """CREATE TABLE `{db}`.`{name}` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `c_int` INT NOT NULL DEFAULT 0,
  `c_dt` DATETIME NULL,
  `c_dec` DECIMAL(18,4) NULL,
  `c_str` VARCHAR(64) NULL,
  `c_null` VARCHAR(64) NULL,
  `payload` {PDEF},
  PRIMARY KEY (`id`)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4"""

T2_DDL = """CREATE TABLE `{db}`.`{name}` (
  `k` VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  `c_int` INT NOT NULL DEFAULT 0,
  `c_dt` DATETIME NULL,
  `c_dec` DECIMAL(18,4) NULL,
  `c_str` VARCHAR(64) NULL,
  `c_null` VARCHAR(64) NULL,
  `payload` {PDEF},
  PRIMARY KEY (`k`)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4"""

T3_DDL = """CREATE TABLE `{db}`.`{name}` (
  `a` INT NOT NULL,
  `b` BIGINT UNSIGNED NOT NULL,
  `c_int` INT NOT NULL DEFAULT 0,
  `c_dt` DATETIME NULL,
  `c_dec` DECIMAL(18,4) NULL,
  `c_str` VARCHAR(64) NULL,
  `c_null` VARCHAR(64) NULL,
  `payload` {PDEF},
  PRIMARY KEY (`a`,`b`)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4"""

STR_KEY = ("CONCAT(ELT(({rn} % 5) + 1, 'k','a,b','c\\\\Nd','e  f','中文'), "
           "LPAD({rn},12,'0'))")


def build_tables(total_gb):
    tables = []
    big_gb = total_gb / (len(DBS) * len(ROW_SIZES))

    # 主表：3 库 × 5 档行宽
    for sz in ROW_SIZES:
        tag = "512b" if sz == 512 else ("%dk" % (sz // 1024))
        tables.append(tbl("tcs_db1", "t1_" + tag, sz, T1_DDL,
                          ["id"] + COMMON_COLS + ["payload"],
                          ["{rn}"] + common_exprs() + [PAYLOAD], gb=big_gb))
        tables.append(tbl("tcs_db2", "t2_" + tag, sz, T2_DDL,
                          ["k"] + COMMON_COLS + ["payload"],
                          [STR_KEY] + common_exprs() + [PAYLOAD], gb=big_gb))
        tables.append(tbl("tcs_db3", "t3_" + tag, sz, T3_DDL,
                          ["a", "b"] + COMMON_COLS + ["payload"],
                          ["({rn} % 50)", "{rn}"] + common_exprs() + [PAYLOAD], gb=big_gb))

    # ── tcs_db1 ──
    tables.append(tbl("tcs_db1", "t1_col_types", SMALL_ROW_BYTES,
        """CREATE TABLE `{db}`.`{name}` (
  `id` BIGINT UNSIGNED NOT NULL,
  `c_tinyint` TINYINT NULL, `c_tinyint_u` TINYINT UNSIGNED NULL,
  `c_smallint` SMALLINT NULL, `c_smallint_u` SMALLINT UNSIGNED NULL,
  `c_mediumint` MEDIUMINT NULL, `c_mediumint_u` MEDIUMINT UNSIGNED NULL,
  `c_int` INT NULL, `c_int_u` INT UNSIGNED NULL,
  `c_bigint` BIGINT NULL, `c_bigint_u` BIGINT UNSIGNED NULL,
  `c_float` FLOAT NULL, `c_double` DOUBLE NULL, `c_decimal` DECIMAL(18,4) NULL,
  `c_char` CHAR(16) NULL, `c_varchar` VARCHAR(64) NULL,
  `c_enum` ENUM('a','b','c') NULL,
  `c_binary` BINARY(8) NULL, `c_varbinary` VARBINARY(16) NULL,
  `c_date` DATE NULL, `c_time` TIME NULL,
  `c_datetime` DATETIME NULL, `c_timestamp` TIMESTAMP NULL,
  `c_text` TEXT NULL, `c_blob` BLOB NULL, `c_json` JSON NULL,
  `payload` {PDEF},
  PRIMARY KEY (`id`)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4""",
        ["id", "c_tinyint", "c_tinyint_u", "c_smallint", "c_smallint_u",
         "c_mediumint", "c_mediumint_u", "c_int", "c_int_u", "c_bigint",
         "c_bigint_u", "c_float", "c_double", "c_decimal", "c_char",
         "c_varchar", "c_enum", "c_binary", "c_varbinary", "c_date",
         "c_time", "c_datetime", "c_timestamp", "c_text", "c_blob", "c_json",
         "payload"],
        ["{rn}",
         "IF({rn} % 2 = 0, NULL, ({rn} % 127))", "IF({rn} % 2 = 0, NULL, ({rn} % 255))",
         "IF({rn} % 2 = 0, NULL, -({rn} % 30000))", "IF({rn} % 2 = 0, NULL, ({rn} % 65535))",
         "IF({rn} % 2 = 0, NULL, -({rn} % 8000000))", "IF({rn} % 2 = 0, NULL, ({rn} % 16000000))",
         "IF({rn} % 2 = 0, NULL, -({rn} % 2000000000))", "IF({rn} % 2 = 0, NULL, ({rn} % 4000000000))",
         "IF({rn} % 2 = 0, NULL, -({rn} * 100000))", "IF({rn} % 2 = 0, NULL, ({rn} * 100000))",
         "IF({rn} % 2 = 0, NULL, ({rn} * 1.1))", "IF({rn} % 2 = 0, NULL, ({rn} * 1.1))",
         "IF({rn} % 2 = 0, NULL, ROUND({rn} / 7, 4))",
         "IF({rn} % 2 = 0, NULL, CONCAT('c', {rn}))",
         "IF({rn} % 2 = 0, NULL, CONCAT(ELT(({rn} % 4) + 1,'v','a,b','中文','t  t'), {rn}))",
         "IF({rn} % 2 = 0, NULL, ELT(({rn} % 3) + 1, 'a','b','c'))",
         "IF({rn} % 2 = 0, NULL, UNHEX(LPAD(HEX({rn}),16,'0')))",
         "IF({rn} % 2 = 0, NULL, UNHEX(LPAD(HEX({rn}),32,'0')))",
         "IF({rn} % 2 = 0, NULL, DATE_ADD('2000-01-01', INTERVAL ({rn} % 3000000) DAY))",
         "IF({rn} % 2 = 0, NULL, SEC_TO_TIME({rn} % 86400))",
         "IF({rn} % 2 = 0, NULL, DATE_ADD('2020-01-01 00:00:00', INTERVAL ({rn} % 50000000) SECOND))",
         "IF({rn} % 2 = 0, NULL, DATE_ADD('2020-01-01 00:00:00', INTERVAL ({rn} % 50000000) SECOND))",
         "IF({rn} % 2 = 0, NULL, CONCAT('t', {rn}))",
         "IF({rn} % 2 = 0, NULL, UNHEX(LPAD(HEX({rn}),8,'0')))",
         "IF({rn} % 2 = 0, NULL, JSON_OBJECT('a', {rn}, 'b', CONCAT('v', {rn})))",
         PAYLOAD],
        rows=SMALL_ROWS))

    tables.append(tbl("tcs_db1", "t1_no_index", SMALL_ROW_BYTES,
        """CREATE TABLE `{db}`.`{name}` (
  `id` BIGINT UNSIGNED NOT NULL,
  `c_str` VARCHAR(64) NULL,
  `payload` {PDEF}
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4""",
        ["id", "c_str", "payload"],
        ["{rn}", "IF({rn} % 5 = 0, NULL, CONCAT('n', {rn}))", PAYLOAD],
        rows=SMALL_ROWS))

    # ── tcs_db2 ──
    tables.append(tbl("tcs_db2", "t2_uk_nullable", SMALL_ROW_BYTES,
        """CREATE TABLE `{db}`.`{name}` (
  `id` BIGINT UNSIGNED NOT NULL,
  `k` VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
  `payload` {PDEF},
  UNIQUE KEY `uk_k` (`k`)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4""",
        ["id", "k", "payload"],
        ["{rn}",
         "IF({rn} % 10 < 3, NULL, CONCAT(ELT(({rn} % 4) + 1, 'k','x,y','中文','p  q'), "
         "LPAD({rn},12,'0')))",
         PAYLOAD],
        rows=SMALL_ROWS))

    tables.append(tbl("tcs_db2", "t2_null_vs_empty", SMALL_ROW_BYTES,
        """CREATE TABLE `{db}`.`{name}` (
  `id` BIGINT UNSIGNED NOT NULL,
  `k` VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
  `k2` VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL DEFAULT '',
  `payload` {PDEF},
  PRIMARY KEY (`id`)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4""",
        ["id", "k", "k2", "payload"],
        ["{rn}", "IF({rn} % 2 = 0, NULL, '')",
         "IF({rn} % 3 = 0, '', CONCAT('x', {rn}))", PAYLOAD],
        rows=SMALL_ROWS))

    tables.append(tbl("tcs_db2", "t2_empty", SMALL_ROW_BYTES,
        T1_DDL, ["id"] + COMMON_COLS + ["payload"],
        ["{rn}"] + common_exprs() + [PAYLOAD], rows=0))

    tables.append(tbl("tcs_db2", "t2_one_row", SMALL_ROW_BYTES,
        T1_DDL, ["id"] + COMMON_COLS + ["payload"],
        ["{rn}"] + common_exprs() + [PAYLOAD], rows=1))

    # ── tcs_db3 ──
    tables.append(tbl("tcs_db3", "t3_uk_nullable", SMALL_ROW_BYTES,
        """CREATE TABLE `{db}`.`{name}` (
  `id` BIGINT UNSIGNED NOT NULL,
  `a` INT NULL,
  `b` BIGINT UNSIGNED NOT NULL,
  `payload` {PDEF},
  UNIQUE KEY `uk_ab` (`a`,`b`)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4""",
        ["id", "a", "b", "payload"],
        ["{rn}", "IF({rn} % 5 = 0, NULL, {rn})", "{rn}", PAYLOAD],
        rows=SMALL_ROWS))

    tables.append(tbl("tcs_db3", "t3_enum_uk", SMALL_ROW_BYTES,
        """CREATE TABLE `{db}`.`{name}` (
  `e` ENUM('a','b','c') NOT NULL,
  `id` BIGINT UNSIGNED NOT NULL,
  `payload` {PDEF},
  UNIQUE KEY `uk_e_id` (`e`,`id`)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4""",
        ["e", "id", "payload"],
        ["ELT(({rn} % 3) + 1, 'a','b','c')", "{rn}", PAYLOAD],
        rows=SMALL_ROWS))

    tables.append(tbl("tcs_db3", "t3_big_row", 11 * 1024 * 1024,
        """CREATE TABLE `{db}`.`{name}` (
  `id` BIGINT UNSIGNED NOT NULL,
  `payload` MEDIUMTEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4""",
        ["id", "payload"], ["{rn}", "REPEAT('a', 11000000)"],
        rows=3, no_calib=True,
        pdef="MEDIUMTEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL"))

    return tables


# ─────────────────────────── 渲染 ───────────────────────────

def render_ddl(tb, payload_len):
    ddl = tb["ddl"].replace("{db}", tb["db"]).replace("{name}", tb["name"])
    return ddl.replace("{PDEF}", tb["pdef"].replace("{P}", str(payload_len)))


def insert_stmt(tb, base, n, args, payload_len):
    reps = max(1, (payload_len - 20 + 31) // 32)
    exprs = []
    for e in tb["exprs"]:
        e = e.replace("{rn}", "(s.n + %d)" % base)
        e = e.replace("{SEED}", args.seed)
        e = e.replace("{REPS}", str(reps))
        e = e.replace("{P}", str(payload_len))
        exprs.append(e)
    cols = ", ".join("`%s`" % c for c in tb["cols"])
    return ("INSERT IGNORE INTO `%s`.`%s` (%s) SELECT %s FROM `%s`.`%s` s WHERE s.n <= %d;"
            % (tb["db"], tb["name"], cols, ", ".join(exprs), AUX_DB, NUM_TBL, n))


def batch_rows(tb, args):
    return max(1, min(NUM_ROWS, (args.batch_mb * 1024 * 1024) // max(1, tb["row"])))


def table_rows(tb, args):
    n = int(tb["gb"] * 1e9 / tb["row"]) if tb["gb"] > 0 else tb["rows"]
    if args.max_rows:
        n = min(n, args.max_rows)
    return n


# ─────────────────────────── 阶段 ───────────────────────────

def phase_ddl(args, tables):
    for db in DBS:
        mysql_run(args, "CREATE DATABASE IF NOT EXISTS `%s` DEFAULT CHARSET utf8mb4;" % db)
    print("[ddl] 3 个库已就绪")


def _digit(n):
    return " UNION ALL ".join("SELECT %d n" % i for i in range(n))


def phase_num(args):
    mysql_run(args, "CREATE TABLE IF NOT EXISTS `%s`.`%s` "
                    "(n INT NOT NULL PRIMARY KEY) ENGINE=InnoDB;" % (AUX_DB, NUM_TBL))
    cnt = mysql_scalar(args, "SELECT COUNT(*) FROM `%s`.`%s`" % (AUX_DB, NUM_TBL))
    if cnt and int(cnt or 0) >= NUM_ROWS:
        print("[num] 数字表 %s.%s 已存在，%s 行" % (AUX_DB, NUM_TBL, cnt))
        return
    mysql_run(args, "TRUNCATE TABLE `%s`.`%s`;" % (AUX_DB, NUM_TBL))
    # 6 个 10 行派生表交叉连接，一次生成 100 万行
    t = _digit(10)
    sql = ("INSERT INTO `%s`.`%s` (n) SELECT a.n + 10*b.n + 100*c.n + 1000*d.n "
           "+ 10000*e.n + 100000*f.n + 1 FROM (%s) a, (%s) b, (%s) c, (%s) d, (%s) e, (%s) f;"
           % (AUX_DB, NUM_TBL, t, t, t, t, t, t))
    mysql_run(args, sql)
    mysql_run(args, "ANALYZE TABLE `%s`.`%s`;" % (AUX_DB, NUM_TBL))
    print("[num] 数字表 %s.%s 就绪，%d 行" % (AUX_DB, NUM_TBL, NUM_ROWS))


def measure_avg(args, tb):
    """DATA_LENGTH（精确字节数）/ COUNT(*)（精确行数），避开 TABLE_ROWS 估算误差。"""
    data = mysql_scalar(args, "SELECT IFNULL(DATA_LENGTH,0) FROM information_schema.TABLES "
                              "WHERE TABLE_SCHEMA = '%s' AND TABLE_NAME = '%s'"
                              % (tb["db"], tb["name"]))
    cnt = mysql_scalar(args, "SELECT COUNT(*) FROM `%s`.`%s`" % (tb["db"], tb["name"]))
    try:
        d, n = int(data), int(cnt)
    except ValueError:
        return 0
    return d // n if n > 0 else 0


def calibrate_one(args, tb):
    if tb["no_calib"]:
        return tb["name"], 0
    target = tb["row"]
    tol = max(2, int(target * 0.03))
    p = max(64, int(target * 0.92))
    avg = 0
    built = None
    for _ in range(6):
        if built != p:
            mysql_run(args, "DROP TABLE IF EXISTS `%s`.`%s`;" % (tb["db"], tb["name"]))
            mysql_run(args, render_ddl(tb, p) + ";")
            built = p
        mysql_run(args, insert_stmt(tb, 0, min(SMALL_ROWS, NUM_ROWS), args, p))
        mysql_run(args, "ANALYZE TABLE `%s`.`%s`;" % (tb["db"], tb["name"]))
        avg = measure_avg(args, tb)
        if avg <= 0 or abs(avg - target) <= tol:
            break
        np_ = max(64, p + (target - avg))
        if np_ == p:
            break
        p = np_
    tb["payload_len"] = p
    tb["avg"] = avg
    return tb["name"], avg


def phase_calibrate(args, tables):
    # 校准读的是 InnoDB 统计值，并发插入会把它搅乱，这里刻意压低并发
    workers = max(1, min(args.parallel, 6))
    print("[calibrate] 行宽校准开始（%d 张表，并发 %d）" % (len(tables), workers))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(calibrate_one, args, tb): tb for tb in tables}
        for f in as_completed(futs):
            tb = futs[f]
            try:
                name, avg = f.result()
            except Exception as e:
                print("[calibrate] %s.%s 失败: %s" % (tb["db"], tb["name"], e))
                raise
            flag = "OK" if tb["no_calib"] or abs(avg - tb["row"]) <= max(2, int(tb["row"] * 0.03)) else "偏差大"
            print("  %-14s %-16s 目标=%-6d 实测 avg=%-6d payload=%-6d %s"
                  % (tb["db"], tb["name"], tb["row"], avg, tb["payload_len"], flag))
    print("[calibrate] 完成")


def load_one(args, tb):
    rows = table_rows(tb, args)
    mysql_run(args, render_ddl(tb, tb["payload_len"]).replace(
        "CREATE TABLE", "CREATE TABLE IF NOT EXISTS", 1) + ";")
    mysql_run(args, "TRUNCATE TABLE `%s`.`%s`;" % (tb["db"], tb["name"]))
    if rows <= 0:
        return tb, 0, 0.0
    bs = batch_rows(tb, args)
    stmts, done = [], 0
    while done < rows:
        n = min(bs, rows - done)
        stmts.append(insert_stmt(tb, done, n, args, tb["payload_len"]))
        done += n
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.batch_parallel) as pool:
        futs = [pool.submit(mysql_run, args, s) for s in stmts]
        for f in as_completed(futs):
            f.result()
    return tb, rows, time.time() - t0


def phase_load(args, tables):
    total_rows = sum(table_rows(tb, args) for tb in tables)
    print("[load] 开始加载 %d 张表，合计 %d 行" % (len(tables), total_rows))
    done_rows = 0
    with ThreadPoolExecutor(max_workers=args.parallel) as ex:
        futs = {ex.submit(load_one, args, tb): tb for tb in tables}
        for f in as_completed(futs):
            tb, rows, el = f.result()
            done_rows += rows
            print("  %-14s %-16s %12d 行  %7.1fs  累计 %d 行 (%.1f%%)"
                  % (tb["db"], tb["name"], rows, el, done_rows, 100.0 * done_rows / max(1, total_rows)))
    print("[load] 完成")


def phase_status(args, tables):
    sql = ("SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_ROWS, AVG_ROW_LENGTH, DATA_LENGTH, INDEX_LENGTH "
           "FROM information_schema.TABLES WHERE TABLE_SCHEMA IN ('%s') "
           "AND TABLE_NAME NOT LIKE '\\_%%' ORDER BY TABLE_SCHEMA, TABLE_NAME" % "','".join(DBS))
    out = mysql_run(args, sql).strip()
    if not out:
        print("[status] 无数据")
        return
    total = 0
    print("%-12s %-16s %14s %10s %14s %14s" % ("DB", "TABLE", "ROWS", "AVG_ROW", "DATA(G)", "INDEX(G)"))
    for line in out.splitlines():
        f = line.split("\t")
        if len(f) < 6:
            continue
        data = int(f[4] or 0)
        idx = int(f[5] or 0)
        total += data + idx
        print("%-12s %-16s %14s %10s %14.2f %14.2f"
              % (f[0], f[1], f[2], f[3], data / 1e9, idx / 1e9))
    print("合计 %.2f GB" % (total / 1e9))


# ─────────────────────────── 入口 ───────────────────────────

def parse_args():
    p = argparse.ArgumentParser(description="mysql-table-checksum-rs 测试数据构造器")
    p.add_argument("-H", "--host", default="127.0.0.1")
    p.add_argument("-P", "--port", type=int, default=3306)
    p.add_argument("-u", "--user", default="root")
    p.add_argument("-p", "--password", default="")
    p.add_argument("--mysql-bin", default="mysql")
    p.add_argument("--phases", default="ddl,num,calibrate,load",
                   help="逗号分隔：ddl,num,calibrate,load,status")
    p.add_argument("--total-gb", type=float, default=TOTAL_GB, help="目标总数据量，默认 400")
    p.add_argument("--max-rows", type=int, default=0, help="每张表行数上限，调试用")
    p.add_argument("--parallel", type=int, default=24,
                   help="表级并行度，默认 24（每张表一个连接，同表并发写会互相抢锁）")
    p.add_argument("--batch-parallel", type=int, default=1,
                   help="单表内批次并行度，默认 1（同表批次并行收益低且易触发锁等待）")
    p.add_argument("--retry", type=int, default=3, help="锁等待/死锁类错误的自动重试次数，默认 3")
    p.add_argument("--batch-mb", type=int, default=256, help="单批数据量上限，默认 256MB")
    p.add_argument("--seed", default="tcs")
    p.add_argument("--dry-run", action="store_true")
    return p.parse_args()


def main():
    args = parse_args()
    phases = [x.strip() for x in args.phases.split(",") if x.strip()]
    tables = build_tables(args.total_gb)

    if "ddl" in phases:
        phase_ddl(args, tables)
    if "num" in phases:
        phase_num(args)
    if "calibrate" in phases:
        phase_calibrate(args, tables)
    if "load" in phases:
        for tb in tables:
            if tb["payload_len"] <= 0:
                tb["payload_len"] = max(64, int(tb["row"] * 0.92))
        phase_load(args, tables)
    if "status" in phases:
        phase_status(args, tables)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        print(e, file=sys.stderr)
        sys.exit(1)
