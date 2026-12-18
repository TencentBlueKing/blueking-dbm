# -*- coding: utf-8 -*-
import json
import logging
import sys

from backend.utils.log import JsonLineFormatter


def _record(msg, args=(), exc_info=None, lineno=114):
    record = logging.LogRecord(
        name="root",
        level=logging.INFO,
        pathname="/app/backend/db_periodic_task/local_tasks/mongodb_autofix.py",
        lineno=lineno,
        msg=msg,
        args=args,
        exc_info=exc_info,
        func="watch_mongod_backend_fault",
    )
    record.request_id = "ed4c3d07a0794165bf74e5b88686fa96"
    return record


def test_log_is_one_json_line():
    text = JsonLineFormatter(datefmt="%Y-%m-%d %H:%M:%S").format(
        _record("watch_mongod_backend_fault created=%s", (1,))
    )
    assert "\n" not in text
    assert "\r" not in text
    payload = json.loads(text)
    assert payload["levelname"] == "INFO"
    assert payload["request_id"] == "ed4c3d07a0794165bf74e5b88686fa96"
    assert payload["name"] == "root"
    assert payload["pathname"].endswith("mongodb_autofix.py")
    assert payload["lineno"] == 114
    assert payload["funcName"] == "watch_mongod_backend_fault"
    assert payload["message"] == "watch_mongod_backend_fault created=1"
    assert "exc_info" not in payload


def test_traceback_stays_inside_one_json_line():
    formatter = JsonLineFormatter(datefmt="%Y-%m-%d %H:%M:%S")
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        record = _record("watch_mongod_backend_fault error", exc_info=sys.exc_info())
        record.levelno = logging.ERROR
        record.levelname = "ERROR"
        text = formatter.format(record)
    assert "\n" not in text
    payload = json.loads(text)
    assert payload["levelname"] == "ERROR"
    assert payload["message"] == "watch_mongod_backend_fault error"
    assert "RuntimeError: boom" in payload["exc_info"]
    assert "\n" in payload["exc_info"]
    assert record.exc_text == payload["exc_info"]


def test_dict_message_always_str_and_valid_json():
    formatter = JsonLineFormatter(datefmt="%Y-%m-%d %H:%M:%S")
    circular = {"a": 1}
    circular["self"] = circular

    def _reject_constant(value):
        raise AssertionError(f"unexpected non-standard JSON constant: {value}")

    for msg in ({"k": "v"}, {(1, 2): "v"}, circular, {"nan": float("nan"), "inf": float("inf")}):
        text = formatter.format(_record(msg))
        assert "\n" not in text
        assert "\r" not in text
        payload = json.loads(text, parse_constant=_reject_constant)
        assert isinstance(payload["message"], str)


def test_preformatted_exc_text_is_preserved():
    formatter = JsonLineFormatter(datefmt="%Y-%m-%d %H:%M:%S")
    record = _record("failed with cached traceback")
    record.levelno = logging.ERROR
    record.levelname = "ERROR"
    record.exc_text = "Traceback (most recent call last):\nRuntimeError: cached boom"

    text = formatter.format(record)
    assert "\n" not in text
    payload = json.loads(text)
    assert payload["exc_info"] == record.exc_text
