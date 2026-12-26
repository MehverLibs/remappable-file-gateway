# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Archive refusal evidence and hash I/O stay bound to verified handles."""
from pathlib import Path
import os
import struct
import zipfile

import pytest
from fastapi.testclient import TestClient

from conftest import mapping_doc, mapping_entry, save_mapping, small_png, write_rfg_zip
from remappable_file_gateway import ArchiveLimits
from remappable_file_gateway import create_app
from remappable_file_gateway.catalog import scan
from remappable_file_gateway import hashes, sources
from remappable_file_gateway.sources import ChangedDuringHashError, SourceStaleError, verify_rejection


@pytest.mark.parametrize('damage', ['local_name', 'compression'])
def test_unopenable_members_are_unavailable_not_policy(library_root, data_dir, mapping_path, monkeypatch, damage):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'bad': b'abc', 'good': b'xyz'})
    raw = bytearray(path.read_bytes())
    if damage == 'local_name':
        raw[30:33] = b'sad'
    else:
        struct.pack_into('<H', raw, 8, 99)
        struct.pack_into('<H', raw, raw.index(b'PK\x01\x02') + 10, 99)
    path.write_bytes(raw)
    limits = ArchiveLimits(max_member_bytes=1)
    def no_payload(*args, **kwargs):
        pytest.fail('scanning refusal evidence must not read member payload')
    monkeypatch.setattr(zipfile.ZipExtFile, 'read', no_payload)
    snapshot = scan(library_root, archive_limits=limits)
    assert set(snapshot.rejections) == {'p.rfg.zip!/good'}
    assert not snapshot.sources
    save_mapping(mapping_path, mapping_doc(mapping_entry('bad', 'p.rfg.zip!/bad'),
                                          mapping_entry('good', 'p.rfg.zip!/good')))
    with TestClient(create_app(library_root, data_dir, archive_limits=limits)) as client:
        assert client.get('/res/bad').status_code == 503
        assert client.head('/res/bad').status_code == 503
        assert client.get('/res/good').status_code == 403
        assert client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/bad', 'algorithm': 'crc32'}).status_code == 404


@pytest.mark.parametrize('exception', [OSError, RuntimeError, NotImplementedError, EOFError])
def test_failed_refusal_open_does_not_publish_evidence(library_root, monkeypatch, exception):
    write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'abc'})
    def cannot_open(*args, **kwargs):
        raise exception('private diagnostic must not escape')
    monkeypatch.setattr(zipfile.ZipFile, 'open', cannot_open)
    snapshot = scan(library_root, archive_limits=ArchiveLimits(max_member_bytes=1))
    assert not snapshot.sources and not snapshot.rejections
    assert all('private diagnostic' not in issue for issue in snapshot.issues)


def test_refusal_probe_shares_scanner_container_and_closes_member(library_root, monkeypatch):
    write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'abc', 'b': b'xyz'})
    original_zip, original_open = zipfile.ZipFile, zipfile.ZipFile.open
    containers, handles, members = [], [], []
    def observed_zip(file, *args, **kwargs):
        assert not isinstance(file, (str, Path))
        os.fstat(file.fileno())
        handles.append(file)
        archive = original_zip(file, *args, **kwargs)
        containers.append(archive)
        return archive
    def observed_open(archive, *args, **kwargs):
        assert archive in containers
        member = original_open(archive, *args, **kwargs)
        members.append(member)
        return member
    monkeypatch.setattr(zipfile, 'ZipFile', observed_zip)
    monkeypatch.setattr(original_zip, 'open', observed_open)
    snapshot = scan(library_root, archive_limits=ArchiveLimits(max_entries=1))
    assert len(snapshot.rejections) == 2
    assert len(containers) == 1 and len(members) == 2
    assert all(handle.closed for handle in handles + members)
    assert containers[0].fp is None
    assert len({id(rejection) for rejection in snapshot.rejections.values()}) == 1


@pytest.mark.parametrize('algorithm', ['crc32', 'sha256', 'ahash'])
def test_hash_uses_one_verified_container(library_root, monkeypatch, algorithm):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'a.png': small_png()})
    source = scan(library_root).sources['p.rfg.zip!/a.png']
    original, original_fstat = zipfile.ZipFile, os.fstat
    handles, archives, verified_fds = [], [], []
    def observed_fstat(fd):
        result = original_fstat(fd)
        verified_fds.append(fd)
        return result
    def observed(file, *args, **kwargs):
        assert not isinstance(file, (str, Path)), 'ZIP hash must not reopen by filename'
        assert file.fileno() in verified_fds, 'application must fstat before parsing ZIP metadata'
        assert original_fstat(file.fileno()).st_size == source.physical_size
        handles.append(file)
        archive = original(file, *args, **kwargs)
        archives.append(archive)
        return archive
    monkeypatch.setattr(zipfile, 'ZipFile', observed)
    monkeypatch.setattr(os, 'fstat', observed_fstat)
    assert hashes.compute_hash(library_root, source, algorithm)[1] == ('reused' if algorithm == 'crc32' else 'computed')
    assert len(handles) == len(archives) == 1
    assert handles[0].closed and archives[0].fp is None


@pytest.mark.parametrize('algorithm', ['crc32', 'sha256', 'ahash'])
def test_replacement_before_hash_open_is_stale(library_root, monkeypatch, algorithm):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'a.png': small_png()})
    source = scan(library_root).sources['p.rfg.zip!/a.png']
    replacement = write_rfg_zip(library_root, 'replacement.tmp', {'a.png': small_png()})
    with zipfile.ZipFile(replacement, 'a') as archive:
        archive.comment = b'different container, same member facts'
    original = hashes._verify
    replaced = False
    def replace_after_path_check(root, src):
        nonlocal replaced
        result = original(root, src)
        if not replaced:
            replaced = True
            replacement.replace(path)
        return result
    monkeypatch.setattr(hashes, '_verify', replace_after_path_check)
    with pytest.raises(SourceStaleError):
        hashes.compute_hash(library_root, source, algorithm)


@pytest.mark.parametrize('algorithm', ['crc32', 'sha256'])
def test_hash_change_after_metadata_is_terminal_changed(library_root, monkeypatch, algorithm):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'ordinary small data'})
    source = scan(library_root).sources['p.rfg.zip!/a']
    original = hashes.checked_member
    def change_after_metadata(*args, **kwargs):
        info = original(*args, **kwargs)
        with path.open('ab') as output:
            output.write(b'container changed')
        return info
    monkeypatch.setattr(hashes, 'checked_member', change_after_metadata)
    with pytest.raises(ChangedDuringHashError):
        hashes.compute_hash(library_root, source, algorithm)


@pytest.mark.parametrize('failure', ['metadata', 'read', 'close_generator'])
def test_hash_handles_close_on_failure_or_generator_close(library_root, monkeypatch, failure):
    write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'small body'})
    source = scan(library_root).sources['p.rfg.zip!/a']
    original_zip, original_open = zipfile.ZipFile, zipfile.ZipFile.open
    handles, archives, members = [], [], []
    def observed_zip(file, *args, **kwargs):
        if not isinstance(file, (str, Path)):
            handles.append(file)
        result = original_zip(file, *args, **kwargs)
        archives.append(result)
        return result
    def observed_open(archive, *args, **kwargs):
        member = original_open(archive, *args, **kwargs)
        members.append(member)
        return member
    monkeypatch.setattr(zipfile, 'ZipFile', observed_zip)
    monkeypatch.setattr(original_zip, 'open', observed_open)
    if failure == 'metadata':
        def bad_metadata(*args, **kwargs):
            raise ValueError('invalid member')
        monkeypatch.setattr(hashes, 'checked_member', bad_metadata)
        with pytest.raises(SourceStaleError):
            hashes.compute_hash(library_root, source, 'crc32')
    elif failure == 'read':
        def bad_read(*args, **kwargs):
            raise OSError('read failed')
        monkeypatch.setattr(zipfile.ZipExtFile, 'read', bad_read)
        with pytest.raises(SourceStaleError):
            hashes.compute_hash(library_root, source, 'sha256')
    else:
        chunks = hashes._chunks(library_root, source)
        assert next(chunks) == b'small body'
        chunks.close()
    assert len(handles) == 1
    assert all(item.closed for item in handles + members)
    assert all(archive.fp is None for archive in archives)


@pytest.mark.parametrize('entrypoint', ['GET', 'HEAD', 'hash', 'dav'])
def test_refusal_open_path_replacement_never_remains_403(library_root, data_dir, mapping_path, monkeypatch, entrypoint):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'abc'})
    save_mapping(mapping_path, mapping_doc(mapping_entry('file', 'p.rfg.zip!/a')))
    limits = ArchiveLimits(max_member_bytes=1)
    app = create_app(library_root, data_dir, archive_limits=limits, enable_webdav=True)
    with TestClient(app) as client:
        replacement = write_rfg_zip(library_root, 'replacement.tmp', {'a': b'abc'})
        with zipfile.ZipFile(replacement, 'a') as archive:
            archive.comment = b'replacement'
        original_open, original_stat = sources.open_source, Path.stat
        swapped = False
        handles = []
        def swap_after_open(candidate, *args, **kwargs):
            nonlocal swapped
            handle = original_open(candidate, *args, **kwargs)
            if candidate == path and not swapped:
                swapped = True
                handles.append(handle)
                # Model the replacement's identity without requiring the OS to
                # allow unlinking a file while its old handle is still open.
            return handle
        def swapped_stat(candidate, *args, **kwargs):
            if candidate == path and swapped:
                return original_stat(replacement, *args, **kwargs)
            return original_stat(candidate, *args, **kwargs)
        monkeypatch.setattr(sources, 'open_source', swap_after_open)
        monkeypatch.setattr(Path, 'stat', swapped_stat)
        if entrypoint == 'hash':
            response = client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/a', 'algorithm': 'crc32'})
            assert response.status_code == 200 and response.json()['code'] == 'source_stale'
        elif entrypoint == 'dav':
            response = client.request('PROPFIND', '/res/file', headers={'Depth': '0'})
            assert response.status_code == 207 and '503 Service Unavailable' in response.text
            assert 'archive-policy-denied' not in response.text
        else:
            response = client.request(entrypoint, '/res/file')
            assert response.status_code == 503
        assert swapped and handles[0].closed


def test_refusal_post_open_symlink_is_unverified(library_root, monkeypatch):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'abc'})
    rejection = scan(library_root, archive_limits=ArchiveLimits(max_member_bytes=1)).rejections['p.rfg.zip!/a']
    original_open, original_is_symlink = sources.open_source, Path.is_symlink
    handles = []
    def symlink_after_open(candidate, *args, **kwargs):
        handle = original_open(candidate, *args, **kwargs)
        if candidate == path:
            handles.append(handle)
        return handle
    def became_symlink(candidate):
        if candidate == path and handles:
            return True
        return original_is_symlink(candidate)
    monkeypatch.setattr(sources, 'open_source', symlink_after_open)
    monkeypatch.setattr(Path, 'is_symlink', became_symlink)
    with pytest.raises(SourceStaleError):
        verify_rejection(library_root, rejection)
    assert handles[0].closed
