# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The Drive calls the weekly copy makes: refresh, upload in chunks with resume, delete.

The real client and uploader, over an httpx transport to ``FakeDrive``.
"""

from __future__ import annotations

import os

import pytest
from app.drive_copy.google_drive import DriveError, GoogleDriveClient
from app.drive_copy.upload import CHUNK_BYTES, ResumableUpload

from tests.drive_fakes import ACCESS_TOKEN, BASE, FakeDrive

MIB = 1024 * 1024


def _client(drive: FakeDrive) -> GoogleDriveClient:
    return GoogleDriveClient(
        client_id="drive-client",
        client_secret="secret",  # noqa: S106 — a fake
        base_url=BASE,
        transport=drive.transport(),
    )


def _uploader(client: GoogleDriveClient, uri: str, slept: list[float]) -> ResumableUpload:
    return ResumableUpload(
        uri,
        ACCESS_TOKEN,
        refresh=lambda: client.refresh_access_token("1//refresh"),
        transport=client.transport,
        sleep=slept.append,
    )


def _upload(drive: FakeDrive, pieces: list[bytes], slept: list[float] | None = None) -> str:
    """Upload the pieces as one file, written the way the run writes them."""
    client = _client(drive)
    uri = client.start_upload(ACCESS_TOKEN, name="copy.zip", folder_id="folder-1")
    with _uploader(client, uri, slept if slept is not None else []) as up:
        for piece in pieces:
            up.write(piece)
        return up.finish()


def test_chunks_are_8_mib_until_the_last_which_names_the_total() -> None:
    drive = FakeDrive()
    pieces = [os.urandom(3 * MIB + 17) for _ in range(7)]  # 21 MiB and change
    data = b"".join(pieces)

    file_id = _upload(drive, pieces)

    assert drive.files[file_id] == ("copy.zip", "folder-1", data)
    assert CHUNK_BYTES == 8 * MIB
    assert drive.chunk_sizes == [CHUNK_BYTES, CHUNK_BYTES]
    assert [put.endswith("/*") for put in drive.puts] == [True, True, False]
    assert drive.puts[-1] == f"bytes {2 * CHUNK_BYTES}-{len(data) - 1}/{len(data)}"


def test_an_archive_of_exactly_one_chunk_is_sent_as_the_last_chunk() -> None:
    drive = FakeDrive()
    data = os.urandom(CHUNK_BYTES)

    file_id = _upload(drive, [data])

    assert drive.files[file_id][2] == data
    assert drive.puts == [f"bytes 0-{CHUNK_BYTES - 1}/{CHUNK_BYTES}"]


def test_a_503_mid_upload_resumes_from_the_offset_drive_reports() -> None:
    drive = FakeDrive()
    data = os.urandom(2 * CHUNK_BYTES + 5)
    kept = 3 * 256 * 1024
    slept: list[float] = []
    client = _client(drive)
    uri = client.start_upload(ACCESS_TOKEN, name="copy.zip", folder_id="folder-1")
    with _uploader(client, uri, slept) as up:
        up.write(data[: CHUNK_BYTES + 1])  # sends the first chunk
        drive.fail = [(503, kept)]  # Drive keeps 768 KiB of the second chunk, then fails
        up.write(data[CHUNK_BYTES + 1 :])
        file_id = up.finish()

    assert drive.files[file_id][2] == data
    resumed_at = CHUNK_BYTES + kept
    assert drive.puts[1:4] == [
        f"bytes {CHUNK_BYTES}-{2 * CHUNK_BYTES - 1}/*",
        "bytes */*",
        f"bytes {resumed_at}-{2 * CHUNK_BYTES - 1}/*",
    ]
    assert slept == [2.0]


@pytest.mark.parametrize("status", [429, 500, 502])
def test_a_busy_drive_is_retried_with_backoff(status: int) -> None:
    drive = FakeDrive(fail=[(status, 0), (status, 0)])
    slept: list[float] = []
    data = os.urandom(MIB)

    file_id = _upload(drive, [data], slept)

    assert drive.files[file_id][2] == data
    assert slept == [2.0, 4.0]


def test_the_upload_gives_up_after_its_tries() -> None:
    drive = FakeDrive(fail=[(503, 0)] * 10)

    with pytest.raises(DriveError) as caught:
        _upload(drive, [os.urandom(MIB)])

    assert caught.value.code == "UPLOAD_FAILED"
    assert not drive.files


def test_an_access_token_that_runs_out_mid_upload_is_refreshed_and_the_upload_resumes() -> None:
    drive = FakeDrive()
    data = os.urandom(2 * CHUNK_BYTES + 5)
    slept: list[float] = []
    client = _client(drive)
    uri = client.start_upload(ACCESS_TOKEN, name="copy.zip", folder_id="folder-1")
    with _uploader(client, uri, slept) as up:
        up.write(data[: CHUNK_BYTES + 1])  # sends the first chunk
        drive.expire_token()
        up.write(data[CHUNK_BYTES + 1 :])
        file_id = up.finish()
        assert up.access_token == drive.access_token != ACCESS_TOKEN

    assert drive.files[file_id][2] == data
    assert drive.refreshes == 1
    assert slept == []


def test_a_401_with_a_fresh_token_is_a_refusal_not_a_withdrawn_grant() -> None:
    drive = FakeDrive(fail=[(401, 0), (401, 0)])
    slept: list[float] = []

    with pytest.raises(DriveError) as caught:
        _upload(drive, [os.urandom(MIB)], slept)

    assert caught.value.code == "UPLOAD_REFUSED"
    assert drive.refreshes == 1
    assert slept == []


def test_a_grant_withdrawn_mid_upload_is_token_revoked() -> None:
    drive = FakeDrive()
    client = _client(drive)
    uri = client.start_upload(ACCESS_TOKEN, name="copy.zip", folder_id="folder-1")
    with _uploader(client, uri, []) as up:
        up.write(os.urandom(CHUNK_BYTES + 1))
        drive.expire_token()
        drive.revoked = True
        with pytest.raises(DriveError) as caught:
            up.finish()

    assert caught.value.code == "TOKEN_REVOKED"


def test_refresh_returns_an_access_token_and_a_withdrawn_grant_is_token_revoked() -> None:
    drive = FakeDrive()
    assert _client(drive).refresh_access_token("1//refresh") == ACCESS_TOKEN

    drive.revoked = True
    with pytest.raises(DriveError) as caught:
        _client(drive).refresh_access_token("1//refresh")
    assert caught.value.code == "TOKEN_REVOKED"


@pytest.mark.parametrize(
    ("status", "error"), [(401, "invalid_client"), (400, "unauthorized_client"), (500, "x")]
)
def test_a_refresh_refused_for_another_reason_is_not_a_withdrawn_grant(
    status: int, error: str
) -> None:
    drive = FakeDrive(token_refusal=(status, error))

    with pytest.raises(DriveError) as caught:
        _client(drive).refresh_access_token("1//refresh")

    assert caught.value.code == "GOOGLE_REFUSED"


def test_a_401_from_drive_outside_the_upload_is_not_a_withdrawn_grant() -> None:
    drive = FakeDrive()
    drive.expire_token()

    with pytest.raises(DriveError) as caught:
        _client(drive).start_upload(ACCESS_TOKEN, name="copy.zip", folder_id="folder-1")

    assert caught.value.code == "GOOGLE_REFUSED"


def test_an_upload_into_a_folder_that_is_gone_says_so() -> None:
    with pytest.raises(DriveError) as caught:
        _client(FakeDrive(folders=set())).start_upload(
            ACCESS_TOKEN, name="copy.zip", folder_id="folder-1"
        )
    assert caught.value.code == "FOLDER_NOT_FOUND"


def test_deleting_a_copy_already_gone_is_not_an_error_and_a_refusal_is() -> None:
    drive = FakeDrive(files={"file-a": ("a.zip", "folder-1", b"a")})
    client = _client(drive)

    client.delete_file(ACCESS_TOKEN, "file-a")
    client.delete_file(ACCESS_TOKEN, "file-a")  # 404 now

    drive.delete_status["file-b"] = 500
    with pytest.raises(DriveError):
        client.delete_file(ACCESS_TOKEN, "file-b")
    assert drive.deleted == ["file-a"]
