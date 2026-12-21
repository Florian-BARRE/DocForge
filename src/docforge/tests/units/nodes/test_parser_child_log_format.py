# ====== Code Summary ======
# The parse subprocess' own console line: rendered through the worker's logger with the child's
# format, it must show the level by name ("WARNING", "INFO"), the pid marker and the message.

import io
import os

import pytest
from loggerplusplus import loggerplusplus

from shared_libs.pipelines.ingest.nodes.parse.parser.docling_base.subprocess import child


@pytest.mark.parametrize("level", ["INFO", "WARNING"])
def test_the_child_line_names_its_level(level: str) -> None:
    sink = io.StringIO()
    sink_id = loggerplusplus.add(sink, level="INFO", format=child._CHILD_LOG_FORMAT)
    try:
        loggerplusplus.log(level, "RapidOCR on cuda")
    finally:
        loggerplusplus.remove(sink_id)
    fields = [field.strip() for field in sink.getvalue().splitlines()[-1].split("|")]
    assert fields[1:] == [level, f"parse-subprocess pid={os.getpid()}", "RapidOCR on cuda"]
