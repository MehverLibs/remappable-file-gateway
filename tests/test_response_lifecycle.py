# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Real ASGI response lifecycle, including cancellation before first iteration."""
import asyncio

import pytest
from starlette.requests import Request

from conftest import mapping_doc, mapping_entry, write_file, write_rfg_zip
from remappable_file_gateway import content
from remappable_file_gateway.catalog import scan
from remappable_file_gateway.resource_tree import ResourceView


@pytest.mark.parametrize("archive", [False, True])
@pytest.mark.parametrize("scenario,spec", [
    ("normal", "2.0"), ("normal", "2.4"),
    ("start_error", "2.0"), ("start_error", "2.4"),
    ("cancel_start", "2.0"), ("cancel_start", "2.4"),
    ("disconnect_before_body", "2.0"), ("disconnect_after_body", "2.0"),
    ("body_error", "2.4"),
])
def test_prepared_handles_close_on_asgi_exit(library_root, monkeypatch, archive, scenario, spec):
    if archive:
        write_rfg_zip(library_root, "bundle.rfg.zip", {"data": b"payload"})
        local = "bundle.rfg.zip!/data"
    else:
        write_file(library_root, "source", b"payload")
        local = "source"
    opened = []
    if archive:
        original = content._prepare_archive
        def prepare(*args):
            result = original(*args)
            opened.extend(result)
            return result
        monkeypatch.setattr(content, "_prepare_archive", prepare)
    else:
        original = content._prepare_ordinary
        def prepare(*args):
            result = original(*args)
            opened.append(result)
            return result
        monkeypatch.setattr(content, "_prepare_ordinary", prepare)
    scope = {"type": "http", "method": "GET", "path": "/res/file", "headers": [],
             "asgi": {"version": "3.0", "spec_version": spec}}
    view = ResourceView(mapping_doc(mapping_entry("file", local)), scan(library_root).sources, tree=False)
    response = content.response(Request(scope), "file", view, library_root)
    assert response.status_code == 200 and opened

    async def exercise():
        started, body_sent = asyncio.Event(), asyncio.Event()
        never = asyncio.Event()

        async def receive():
            if scenario == "disconnect_before_body":
                await started.wait()
                return {"type": "http.disconnect"}
            if scenario == "disconnect_after_body":
                await body_sent.wait()
                return {"type": "http.disconnect"}
            await never.wait()

        async def send(message):
            if message["type"] == "http.response.start":
                started.set()
                if scenario == "start_error":
                    raise OSError("send start failed")
                if scenario in {"cancel_start", "disconnect_before_body"}:
                    await never.wait()
            elif message.get("body"):
                body_sent.set()
                if scenario == "body_error":
                    raise OSError("body send failed")
                if scenario == "disconnect_after_body":
                    await never.wait()

        task = asyncio.create_task(response(scope, receive, send))
        if scenario == "cancel_start":
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
        failure = None
        try:
            await asyncio.wait_for(task, 2)
        except asyncio.TimeoutError:
            raise
        except BaseException as error:
            failure = error
        if scenario in {"start_error", "body_error", "cancel_start"}:
            assert failure is not None
        else:
            assert failure is None
        # Assert before asyncio.run finalizes async generators; keep strong
        # references to every handle and the response so GC cannot hide a leak.
        if archive:
            container, member, handle = opened
            assert member.closed, "ZIP member leaked"
            assert container.fp is None, "ZipFile leaked"
            assert handle.closed, "archive file leaked"
        else:
            assert opened[0].closed, "ordinary file leaked"

    asyncio.run(exercise())


@pytest.mark.parametrize("archive", [False, True])
def test_response_constructor_failure_closes_prepared_handles(library_root, monkeypatch, archive):
    opened = []
    if archive:
        write_rfg_zip(library_root, "bundle.rfg.zip", {"data": b"payload"})
        local = "bundle.rfg.zip!/data"
        original = content._prepare_archive
        def prepare(*args):
            result = original(*args)
            opened.extend(result)
            return result
        monkeypatch.setattr(content, "_prepare_archive", prepare)
    else:
        write_file(library_root, "source", b"payload")
        local = "source"
        original = content._prepare_ordinary
        def prepare(*args):
            result = original(*args)
            opened.append(result)
            return result
        monkeypatch.setattr(content, "_prepare_ordinary", prepare)

    def fail_init(*args, **kwargs):
        raise RuntimeError("response construction failed")
    monkeypatch.setattr(content.StreamingResponse, "__init__", fail_init)
    view = ResourceView(mapping_doc(mapping_entry("file", local)), scan(library_root).sources, tree=False)
    with pytest.raises(RuntimeError, match="response construction failed"):
        content.response(Request({"type": "http", "method": "GET", "headers": []}), "file", view, library_root)
    if archive:
        container, member, handle = opened
        assert member.closed and container.fp is None and handle.closed
    else:
        assert opened[0].closed


def test_one_close_failure_does_not_prevent_other_handle_cleanup():
    calls = []
    class Handle:
        def __init__(self, name, fail=False):
            self.name, self.fail = name, fail
        def close(self):
            calls.append(self.name)
            if self.fail:
                raise OSError("close failed")

    response = content._PreparedStreamingResponse(iter([]), handles=(
        Handle("first", fail=True), Handle("second"), Handle("third")))
    async def exercise():
        async def receive():
            await asyncio.Event().wait()
        async def send(message):
            pass
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        assert calls == ["first", "second", "third"]
    asyncio.run(exercise())
