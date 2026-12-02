"""Regression and Gate-1 repro tests for Batch B5 (C6 ANIME_SPECIALS_PATTERN + H1 Real-Debrid free status)."""

from datetime import datetime
from unittest.mock import Mock

import pytest

from program.services.downloaders.models import (
    DebridFile,
    InvalidDebridFileException,
    UserInfo,
)
from program.services.downloaders.realdebrid import RealDebridDownloader


def test_movies_and_shows_named_ed_op_nc_not_rejected_as_anime_specials():
    """C6: Titles/paths like Ed (1996), Ed Wood, Op, NC-17, and Special Ed must not be dropped."""
    valid_cases = [
        (
            "/Movies/Ed (1996)/Ed.1996.1080p.BluRay.mkv",
            "Ed.1996.1080p.BluRay.mkv",
            "movie",
        ),
        (
            "/Movies/Ed (1996)/ED.1996.1080p.BluRay.mkv",
            "ED.1996.1080p.BluRay.mkv",
            "movie",
        ),
        (
            "/Movies/Ed.Wood.1994/Ed.Wood.1994.1080p.mkv",
            "Ed.Wood.1994.1080p.mkv",
            "movie",
        ),
        ("/Movies/Op (2022)/Op.2022.1080p.mkv", "Op.2022.1080p.mkv", "movie"),
        ("/Movies/NC-17 (2012)/NC-17.2012.1080p.mkv", "NC-17.2012.1080p.mkv", "movie"),
        (
            "/Movies/Hellsing.Ultimate.OVA.2006.mkv",
            "Hellsing.Ultimate.OVA.2006.mkv",
            "movie",
        ),
        ("/Shows/Ed/Ed.S01E01.1080p.mkv", "Ed.S01E01.1080p.mkv", "show"),
        ("/Ed/Ed.S01E01.1080p.mkv", "Ed.S01E01.1080p.mkv", "show"),
        ("/Movies/Ed (1996)/Ed.1996.mkv", "Ed.1996.mkv", "movie"),
        (
            "[Group] Show (01-12 + OP & ED)/01.mkv",
            "01.mkv",
            "show",
        ),
        (
            "/Shows/Special.Ops.Lioness/Special.Ops.Lioness.S01E01.mkv",
            "Special.Ops.Lioness.S01E01.mkv",
            "show",
        ),
    ]

    for path, filename, filetype in valid_cases:
        df = DebridFile.create(
            filesize_bytes=1_500_000_000,
            filename=filename,
            filetype=filetype,
            path=path,
            file_id=1,
        )
        assert df.filename == filename


def test_real_anime_specials_still_rejected():
    """C6: Genuine anime OP/ED/NCOP/NCED/SP/OVA extras continue to be filtered safely."""
    rejected_cases = [
        ("/Movies/Ed (1996)/Extras/NCED01.mkv", "NCED01.mkv", "movie"),
        ("NCED/01.mkv", "01.mkv", "movie"),
        ("/NCOP1/01.mkv", "01.mkv", "movie"),
        ("/Show/Extras/NCOP1.mkv", "NCOP1.mkv", "show"),
        ("/Show/NCEDv2.mkv", "NCEDv2.mkv", "show"),
        ("/Show/OP/Show - OP01 [1080p].mkv", "Show - OP01 [1080p].mkv", "show"),
        ("/Show/ED/Show - ED1v2 [1080p].mkv", "Show - ED1v2 [1080p].mkv", "show"),
        ("/Show/SP01.mkv", "SP01.mkv", "show"),
        ("/Show/OVA01.mkv", "OVA01.mkv", "show"),
        ("/Show/[Sub] Show - OP [1080p].mkv", "[Sub] Show - OP [1080p].mkv", "show"),
        ("/Show/[Sub] Show - ED [1080p].mkv", "[Sub] Show - ED [1080p].mkv", "show"),
        ("/Show/NCED/01.mkv", "01.mkv", "show"),
        ("/Show/ED/01.mkv", "01.mkv", "show"),
        ("/TorrentFolder/SP/01.mkv", "01.mkv", "show"),
        ("OP/01.mkv", "01.mkv", "show"),
        ("/OP/01.mkv", "01.mkv", "show"),
        ("ED/01.mkv", "01.mkv", "show"),
        ("/ED/01.mkv", "01.mkv", "show"),
        ("NCED/01.mkv", "01.mkv", "show"),
        ("OVA/01.mkv", "01.mkv", "show"),
        ("/SP/01.mkv", "01.mkv", "show"),
        ("/SP01/01.mkv", "01.mkv", "show"),
        (None, "NCOP1.mkv", "show"),
    ]

    for path, filename, filetype in rejected_cases:
        with pytest.raises(InvalidDebridFileException):
            DebridFile.create(
                filesize_bytes=1_500_000_000,
                filename=filename,
                filetype=filetype,
                path=path,
                file_id=1,
            )


def test_realdebrid_validate_premium_rejects_free_accounts():
    """H1: RealDebridDownloader._validate_premium must return False for 'free' accounts."""
    downloader = RealDebridDownloader.__new__(RealDebridDownloader)

    downloader.get_user_info = Mock(
        return_value=UserInfo(
            service="realdebrid",
            username="free_user",
            email="free@example.com",
            user_id=1,
            premium_status="free",
            premium_expires_at=None,
            points=0,
        )
    )
    assert downloader._validate_premium() is False

    downloader.get_user_info = Mock(
        return_value=UserInfo(
            service="realdebrid",
            username="pro_user",
            email="pro@example.com",
            user_id=2,
            premium_status="premium",
            premium_expires_at=datetime(2099, 1, 1),
            points=100,
        )
    )
    assert downloader._validate_premium() is True

    downloader.get_user_info = Mock(return_value=None)
    assert downloader._validate_premium() is False
