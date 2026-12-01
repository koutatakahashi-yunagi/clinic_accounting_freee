import pytest

from clinic_accounting import zengin
from conftest import build_zengin

DETAILS = [(5261, "0"), (12000, "0"), (3000, "1"), (800, "2")]


@pytest.mark.parametrize("newline", [True, False])
def test_parse_result_data(newline):
    zf = zengin.parse(build_zengin("1127", DETAILS, newline=newline))
    assert zf.headers[0].transfer_date_mmdd == "1127"
    assert [d.patient_id for d in zf.details] == ["000001", "000002", "000003", "000004"]
    assert zf.success_amount == 17261
    assert [d.result_name for d in zf.failed] == ["資金不足", "取引なし"]
    assert zf.is_result_data
    assert zf.has_end
    assert zf.trailer_mismatches() == []


def test_utf8_input_is_reencoded():
    raw = build_zengin("1127", DETAILS).decode("cp932").encode("utf-8")
    assert zengin.parse(raw).success_amount == 17261


def test_trailer_mismatch_detected():
    raw = build_zengin("1127", DETAILS).replace(b"0000005261", b"0000005262")
    assert zengin.parse(raw).trailer_mismatches()


def test_request_data_has_no_results():
    zf = zengin.parse(build_zengin("1127", [(1000, " "), (2000, " ")]))
    assert not zf.is_result_data
    assert zf.success_amount == 0


def test_unknown_record_type():
    with pytest.raises(ValueError, match="未知のレコード区分"):
        zengin.parse(b"X".ljust(120, b" "))
