import importlib.util
import pathlib

import pytest

FUNCTIONS = ["send_push", "export_corpus", "admin_summary"]


def load(name):
    path = pathlib.Path(__file__).parent.parent / "functions" / name / "handler.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", FUNCTIONS)
def test_counts_sqs_records(name):
    assert load(name).handler({"Records": [{"body": "x"}, {"body": "y"}]}, None) == {"ok": True, "records": 2}


@pytest.mark.parametrize("name", FUNCTIONS)
def test_scheduled_event_without_records(name):
    assert load(name).handler({"source": "aws.scheduler"}, None) == {"ok": True, "records": 0}
