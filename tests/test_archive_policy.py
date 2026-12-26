# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Instance archive policy, exact refusal evidence, and public error boundaries."""
from dataclasses import FrozenInstanceError
import os
import struct
import zipfile

import pytest
from fastapi.testclient import TestClient

from conftest import (mapping_doc, mapping_entry, save_mapping, small_png,
                      write_file, write_rfg_zip, make_encrypted_zip)
from remappable_file_gateway import ArchiveLimits
from remappable_file_gateway import create_app
from remappable_file_gateway.catalog import scan


def configured(**changes):
    return ArchiveLimits(**changes)


def test_defaults_and_frozen():
    limits = ArchiveLimits()
    assert (limits.max_member_bytes, limits.max_total_bytes, limits.max_entries,
            limits.max_compression_ratio) == (1024**3, 10 * 1024**3, 10000, 200)
    with pytest.raises(FrozenInstanceError):
        limits.max_entries = 1


@pytest.mark.parametrize('field', ['max_member_bytes', 'max_total_bytes', 'max_entries', 'max_compression_ratio'])
@pytest.mark.parametrize('value', [True, False, None, '2', 0, -1, float('nan'), float('inf'), -float('inf')])
def test_invalid_limits(field, value):
    with pytest.raises((TypeError, ValueError)):
        ArchiveLimits(**{field: value})


@pytest.mark.parametrize('field', ['max_member_bytes', 'max_total_bytes', 'max_entries'])
def test_integer_limits_reject_fraction(field):
    with pytest.raises(TypeError):
        ArchiveLimits(**{field: 1.5})


def test_factory_validation(library_root, data_dir):
    for bad in ({}, False, 200):
        with pytest.raises(TypeError):
            create_app(library_root, data_dir, archive_limits=bad)


@pytest.mark.parametrize('size,allowed', [(3, True), (4, True), (5, False)])
def test_member_boundary(library_root, size, allowed):
    write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'x' * size, 'b': b'b'})
    snap = scan(library_root, archive_limits=configured(max_member_bytes=4))
    assert ('p.rfg.zip!/a' in snap.sources) is allowed
    assert ('p.rfg.zip!/a' in snap.rejections) is not allowed
    assert 'p.rfg.zip!/b' in snap.sources


@pytest.mark.parametrize('count,allowed', [(1, True), (2, True), (3, False)])
def test_entries_boundary(library_root, count, allowed):
    write_rfg_zip(library_root, 'p.rfg.zip', {str(i): b'x' for i in range(count)})
    snap = scan(library_root, archive_limits=configured(max_entries=2))
    assert bool(snap.sources) is allowed
    assert bool(snap.rejections) is not allowed


@pytest.mark.parametrize('offset,allowed', [(-0.01, False), (0, True), (0.01, True)])
def test_ratio_boundary(library_root, offset, allowed):
    path = library_root / 'p.rfg.zip'
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('a', b'x' * 128)
    with zipfile.ZipFile(path) as z:
        info = z.getinfo('a')
        ratio = info.file_size / info.compress_size
    snap = scan(library_root, archive_limits=configured(max_compression_ratio=ratio + offset))
    assert bool(snap.sources) is allowed
    assert bool(snap.rejections) is not allowed


@pytest.mark.parametrize('options', [{}, {'enhanced_http': True, 'resource_cache_policy': 'public', 'force_download': True},
                                  {'enable_autoindex': True, 'enable_webdav': True}])
def test_policy_http_and_stale(library_root, data_dir, mapping_path, options):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'abc'})
    save_mapping(mapping_path, mapping_doc(mapping_entry('file', 'p.rfg.zip!/a'),
                                         mapping_entry('ghost', 'p.rfg.zip!/missing')))
    app = create_app(library_root, data_dir, archive_limits=configured(max_member_bytes=2), **options)
    with TestClient(app) as client:
        for method in ('GET', 'HEAD'):
            for headers in ({}, {'Range': 'bytes=0-0'}, {'Range': 'bytes=999-'}, {'If-None-Match': '*'}):
                response = client.request(method, '/res/file', headers=headers)
                assert response.status_code == 403
                assert response.headers['cache-control'] == 'no-store'
                assert not any(h in response.headers for h in ('etag', 'accept-ranges', 'content-range', 'content-disposition'))
                assert response.content == b'' if method == 'HEAD' else response.json() == {'error': {'code': 'archive_policy_denied'}}
        assert client.get('/res/unmapped').status_code == 404
        ghost = client.get('/res/ghost')
        assert ghost.status_code == 503
        assert ghost.headers.get('cache-control') == ('no-store' if options else None)
        for algorithm in ('crc32', 'sha256', 'ahash'):
            response = client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/a', 'algorithm': algorithm})
            assert response.status_code == 403
            assert response.json() == {'error': {'code': 'archive_policy_denied'}}
            assert response.headers['cache-control'] == 'no-store'
        assert client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/missing', 'algorithm': 'sha256'}).status_code == 404
        path.unlink()
        for method in ('GET', 'HEAD'):
            stale = client.request(method, '/res/file', headers={'If-None-Match': '*'})
            assert stale.status_code == 503
            assert stale.headers.get('cache-control') == ('no-store' if options else None)
        failed = client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/a', 'algorithm': 'crc32'})
        assert failed.status_code == 200
        assert failed.json()['status'] == 'failed'
        assert failed.json()['error'] == {'code': 'source_stale', 'message': 'source is unavailable', 'retryable': True}


@pytest.mark.parametrize('field,low,high', [('max_member_bytes', 1, 10000), ('max_total_bytes', 1, 10000),
                                        ('max_entries', 1, 10), ('max_compression_ratio', 0.5, 10000)])
def test_consumers_and_apps_isolated(library_root, data_dir, mapping_path, field, low, high):
    payload = small_png()
    write_rfg_zip(library_root, 'p.rfg.zip', {'image.png': payload, 'other': b'x'})
    save_mapping(mapping_path, mapping_doc(mapping_entry('image', 'p.rfg.zip!/image.png')))
    strict = create_app(library_root, data_dir, archive_limits=configured(**{field: low}), enable_autoindex=True)
    loose = create_app(library_root, data_dir, archive_limits=configured(**{field: high}), enable_autoindex=True)
    with TestClient(strict) as a, TestClient(loose) as b:
        for client, status in ((a, 403), (b, 200), (a, 403), (b, 200)):
            client.get('/api/v1/meta/local')
            assert client.get('/res/image').status_code == status
            assert client.head('/res/image').status_code == status
            for algorithm in ('crc32', 'sha256', 'ahash'):
                response = client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/image.png', 'algorithm': algorithm})
                assert response.status_code == status
                if status == 200:
                    assert response.json()['status'] == 'succeeded'
                    assert response.json()['code'] == ('reused' if algorithm == 'crc32' else 'computed')


def test_listing_policy_and_stale(library_root, data_dir, mapping_path):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'abc'})
    save_mapping(mapping_path, mapping_doc(mapping_entry('file', 'p.rfg.zip!/a')))
    with TestClient(create_app(library_root, data_dir, enable_autoindex=True, enable_webdav=True,
                               archive_limits=configured(max_member_bytes=1))) as client:
        response = client.get('/res/')
        assert response.status_code == 200 and 'forbidden' in response.text
        assert '3 bytes' not in response.text
        response = client.request('PROPFIND', '/res/', headers={'Depth': '1'})
        assert response.status_code == 207
        assert '403 Forbidden' in response.text and 'archive-policy-denied' in response.text
        assert '200 OK' in response.text
        path.unlink()
        assert 'unavailable' in client.get('/res/').text
        response = client.request('PROPFIND', '/res/file', headers={'Depth': '0'})
        assert '503 Service Unavailable' in response.text and 'archive-policy-denied' not in response.text


def test_auth_precedes_diagnosis(library_root, data_dir, mapping_path, monkeypatch):
    write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'abc'})
    save_mapping(mapping_path, mapping_doc(mapping_entry('file', 'p.rfg.zip!/a')))
    class Deny:
        def authorize(self, request, scope):
            return False
    app = create_app(library_root, data_dir, authorizer=Deny(), archive_limits=configured(max_member_bytes=1),
                     enable_autoindex=True, enable_webdav=True)
    with TestClient(app) as client:
        def forbidden(*args, **kwargs):
            pytest.fail('diagnosis before authorization')
        monkeypatch.setattr('remappable_file_gateway._api.ResourceView', forbidden)
        for method, url, kwargs in [('GET', '/res/file', {}), ('HEAD', '/res/file', {}),
                                    ('PROPFIND', '/res/file', {'headers': {'Depth': '0'}}),
                                    ('POST', '/api/v1/hashes', {'json': {'local_path': 'p.rfg.zip!/a', 'algorithm': 'crc32'}})]:
            response = client.request(method, url, **kwargs)
            assert response.status_code == 403
            assert 'archive_policy_denied' not in response.text
            assert str(library_root) not in response.text and 'p.rfg.zip' not in response.text


def test_structural_invalid_not_policy(library_root, data_dir, mapping_path):
    with zipfile.ZipFile(library_root / 'p.rfg.zip', 'w') as z:
        z.writestr('duplicate', b'abc')
        z.writestr('duplicate', b'abc')
        z.writestr('../unsafe', b'abc')
        z.writestr('safe', b'abc')
        link = zipfile.ZipInfo('link')
        link.external_attr = 0o120777 << 16
        z.writestr(link, b'target')
    make_encrypted_zip(library_root / 'e.rfg.zip')
    write_file(library_root, 'broken.rfg.zip', b'bad zip')
    limits = configured(max_entries=1, max_member_bytes=1)
    snap = scan(library_root, archive_limits=limits)
    assert set(snap.rejections) == {'p.rfg.zip!/safe'}
    entries = [mapping_entry(str(i), path) for i, path in enumerate([
        'p.rfg.zip!/duplicate', 'p.rfg.zip!/link', 'e.rfg.zip!/secret.txt',
        'broken.rfg.zip!/a', 'p.rfg.zip!/missing'])]
    save_mapping(mapping_path, mapping_doc(*entries))
    with TestClient(create_app(library_root, data_dir, archive_limits=limits)) as client:
        for i in range(len(entries)):
            assert client.get(f'/res/{i}').status_code == 503


def test_ordinary_collision_and_zip_exempt(library_root, data_dir, mapping_path):
    write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'large'})
    write_file(library_root, 'p.rfg.zip!/a', b'ordinary')
    write_rfg_zip(library_root, 'ordinary.zip', {'a': b'x' * 100})
    limits = configured(max_member_bytes=1, max_total_bytes=1, max_entries=1, max_compression_ratio=0.5)
    snap = scan(library_root, archive_limits=limits)
    assert snap.sources['p.rfg.zip!/a'].member is None
    assert not (snap.sources.keys() & snap.rejections.keys())
    save_mapping(mapping_path, mapping_doc(mapping_entry('file', 'p.rfg.zip!/a'), mapping_entry('zip', 'ordinary.zip')))
    with TestClient(create_app(library_root, data_dir, archive_limits=limits)) as client:
        assert client.get('/res/file').content == b'ordinary'
        assert client.get('/res/zip').content == (library_root / 'ordinary.zip').read_bytes()


def test_zero_compressed_metadata_is_not_policy(library_root):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'x', 'empty': b''})
    raw = bytearray(path.read_bytes())
    start = raw.index(b'PK\x01\x02')
    struct.pack_into('<I', raw, start + 20, 0)
    path.write_bytes(raw)
    snap = scan(library_root, archive_limits=configured(max_compression_ratio=0.1))
    assert 'p.rfg.zip!/a' not in snap.sources and 'p.rfg.zip!/a' not in snap.rejections
    assert 'p.rfg.zip!/empty' in snap.sources


@pytest.mark.parametrize('rejected', [False, True])
def test_scan_discards_facts_changed_during_scan(library_root, monkeypatch, rejected):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'abc'})
    original = zipfile.ZipFile.infolist
    def changing(archive):
        infos = original(archive)
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        return infos
    monkeypatch.setattr(zipfile.ZipFile, 'infolist', changing)
    snap = scan(library_root, archive_limits=configured(max_member_bytes=1 if rejected else 100))
    assert not snap.sources and not snap.rejections
    assert 'ZIP archive changed during scan' in snap.issues


def test_configuration_captured_and_no_request_rescan(library_root, data_dir, mapping_path, monkeypatch):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'a': b'abc'})
    save_mapping(mapping_path, mapping_doc(mapping_entry('file', 'p.rfg.zip!/a')))
    limits = configured(max_member_bytes=1)
    app = create_app(library_root, data_dir, archive_limits=limits, enable_autoindex=True)
    # A hostile bypass of dataclass immutability on the caller's own value must
    # not change the plain validated copy captured by this application.
    object.__setattr__(limits, 'max_member_bytes', 100)
    assert not app.state.catalog_snapshot.sources  # synchronous initialization
    with TestClient(app) as client:
        client.get('/api/v1/meta/local')
        def no_zip(*args, **kwargs):
            pytest.fail('refusal diagnostics must not rescan ZIP metadata')
        monkeypatch.setattr(zipfile, 'ZipFile', no_zip)
        assert client.get('/res/file').status_code == 403
        assert 'forbidden' in client.get('/res/').text
        assert client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/a', 'algorithm': 'crc32'}).status_code == 403
        # Replacing rather than deleting the archive invalidates the old policy
        # evidence even when an application is serving cached catalog facts.
        path.write_bytes(b'broken replacement')
        assert client.head('/res/file').status_code == 503
        assert 'unavailable' in client.get('/res/').text
        result = client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/a', 'algorithm': 'sha256'})
        assert result.status_code == 200 and result.json()['code'] == 'source_stale'


def test_legacy_default_constants_do_not_cap_consumers(library_root, data_dir, mapping_path, monkeypatch):
    from remappable_file_gateway import catalog, content, hashes
    for module in (catalog, content, hashes):
        for name in ('MAX_ZIP_MEMBER_BYTES', 'MAX_ZIP_TOTAL_BYTES', 'MAX_ZIP_ENTRIES', 'MAX_ZIP_RATIO'):
            monkeypatch.setattr(module, name, 1, raising=False)
    write_rfg_zip(library_root, 'p.rfg.zip', {'image.png': small_png(), 'b': b'abc'})
    save_mapping(mapping_path, mapping_doc(mapping_entry('file', 'p.rfg.zip!/image.png')))
    with TestClient(create_app(library_root, data_dir, archive_limits=ArchiveLimits())) as client:
        assert client.get('/res/file').status_code == 200
        for algorithm in ('crc32', 'sha256', 'ahash'):
            result = client.post('/api/v1/hashes', json={'local_path': 'p.rfg.zip!/image.png', 'algorithm': algorithm})
            assert result.status_code == 200 and result.json()['status'] == 'succeeded'


def test_raw_nul_member_is_structural_not_policy(library_root):
    path = write_rfg_zip(library_root, 'p.rfg.zip', {'abc': b'x'})
    # Preserve ZIP header lengths while inserting NUL into both stored names.
    path.write_bytes(path.read_bytes().replace(b'abc', b'a\x00c'))
    snap = scan(library_root, archive_limits=configured(max_compression_ratio=0.1))
    assert not snap.sources and not snap.rejections
    assert 'unsafe ZIP entry' in snap.issues


def test_policy_is_not_a_request_or_mapping_field(library_root, data_dir):
    with TestClient(create_app(library_root, data_dir)) as client:
        assert client.put('/api/v1/meta/map', json={'entries': [], 'archive_limits': {}}).status_code == 400
        assert client.post('/api/v1/hashes', json={'local_path': 'a', 'algorithm': 'crc32', 'archive_limits': {}}).status_code == 400
