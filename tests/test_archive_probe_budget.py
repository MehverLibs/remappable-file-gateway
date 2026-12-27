# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Refusal-header probes have a fixed per-archive work budget."""
import zipfile

import pytest
from fastapi.testclient import TestClient

from conftest import mapping_doc, mapping_entry, save_mapping, write_rfg_zip
from remappable_file_gateway import ArchiveLimits, catalog
from remappable_file_gateway import create_app


@pytest.mark.parametrize('scope', ['archive', 'member'])
@pytest.mark.parametrize('first_fails', [False, True])
def test_probe_budget_limits_attempts_without_dropping_accepted_siblings(
        library_root, monkeypatch, scope, first_fails):
    for name in ('a.rfg.zip', 'b.rfg.zip'):
        with zipfile.ZipFile(library_root / name, 'w') as archive:
            archive.writestr('directory/', b'')
            archive.writestr('first', b'xx')
            archive.writestr('second', b'xx')
            archive.writestr('small', b'x')
    # The first probe exhausts the per-archive budget of 1; the second refused
    # member is not probed. raising=False lets the patch create the attribute
    # if absent.
    monkeypatch.setattr(catalog, '_MAX_REFUSAL_PROBES', 1, raising=False)
    original_open = zipfile.ZipFile.open
    attempts, members, containers, handles = [], [], [], []
    def observed(archive, info, *args, **kwargs):
        attempts.append((archive.fp.name, info.filename))
        containers.append(archive)
        handles.append(archive.fp)
        if first_fails:
            raise OSError('controlled member-open failure')
        member = original_open(archive, info, *args, **kwargs)
        members.append(member)
        return member
    def no_payload(*args, **kwargs):
        pytest.fail('refusal probes must not read member payloads')
    monkeypatch.setattr(zipfile.ZipFile, 'open', observed)
    monkeypatch.setattr(zipfile.ZipExtFile, 'read', no_payload)
    limits = ArchiveLimits(max_entries=1) if scope == 'archive' else ArchiveLimits(max_member_bytes=1)
    snapshot = catalog.scan(library_root, archive_limits=limits)
    assert len(attempts) == 2
    assert [member for _, member in attempts] == ['first', 'first']
    expected = set() if first_fails else {'a.rfg.zip!/first', 'b.rfg.zip!/first'}
    assert set(snapshot.rejections) == expected
    assert set(snapshot.sources) == (set() if scope == 'archive' else {'a.rfg.zip!/small', 'b.rfg.zip!/small'})
    assert snapshot.issues.count('ZIP refusal probe budget exhausted') == 2
    assert all(member.closed for member in members)
    assert all(handle.closed for handle in handles)
    assert all(archive.fp is None for archive in containers)


@pytest.mark.parametrize('scope', ['archive', 'member'])
def test_budget_evidence_statuses(library_root, data_dir, mapping_path, monkeypatch, scope):
    write_rfg_zip(library_root, 'p.rfg.zip', {'first': b'xx', 'second': b'xx', 'small': b'x'})
    save_mapping(mapping_path, mapping_doc(*(mapping_entry(name, f'p.rfg.zip!/{name}')
                                          for name in ('first', 'second', 'small'))))
    monkeypatch.setattr(catalog, '_MAX_REFUSAL_PROBES', 1, raising=False)
    original_open = zipfile.ZipFile.open
    attempts = []
    def observed(archive, info, *args, **kwargs):
        attempts.append(info.filename)
        return original_open(archive, info, *args, **kwargs)
    def no_payload(*args, **kwargs):
        pytest.fail('no refused or unverified payload may be read')
    monkeypatch.setattr(zipfile.ZipFile, 'open', observed)
    monkeypatch.setattr(zipfile.ZipExtFile, 'read', no_payload)
    limits = ArchiveLimits(max_entries=1) if scope == 'archive' else ArchiveLimits(max_member_bytes=1)
    app = create_app(library_root, data_dir, archive_limits=limits, enable_webdav=True, enable_autoindex=True)
    with TestClient(app) as client:
        assert attempts == ['first', 'first']  # initial scan plus lifespan
        for method in ('GET', 'HEAD'):
            response = client.request(method, '/res/first', headers={'If-None-Match': '*', 'Range': 'bytes=0-0'})
            assert response.status_code == 403 and response.headers['cache-control'] == 'no-store'
            assert client.request(method, '/res/second').status_code == 503
        response = client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/first', 'algorithm': 'crc32'})
        assert response.status_code == 403 and response.headers['cache-control'] == 'no-store'
        assert client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/second', 'algorithm': 'crc32'}).status_code == 404
        response = client.request('PROPFIND', '/res/second', headers={'Depth': '0'})
        assert response.status_code == 207 and '503 Service Unavailable' in response.text
        assert 'archive-policy-denied' not in response.text
        response = client.get('/res/')
        assert response.status_code == 200 and 'forbidden' in response.text and 'unavailable' in response.text
        assert attempts == ['first', 'first']  # no request-time probes


def test_probe_cap_is_independent_of_instance_limits(library_root, monkeypatch):
    assert catalog._MAX_REFUSAL_PROBES == 10_000
    write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'xx', 'b': b'xx', 'small': b'x'})
    monkeypatch.setattr(catalog, '_MAX_REFUSAL_PROBES', 1)
    snapshot = catalog.scan(library_root, archive_limits=ArchiveLimits(max_member_bytes=1, max_entries=100_000))
    assert set(snapshot.rejections) == {'p.rfg.zip!/a'}
    assert set(snapshot.sources) == {'p.rfg.zip!/small'}
