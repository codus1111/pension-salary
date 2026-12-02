"""핵심 계산 함수 테스트. 원본 데이터 없이 돈다.

실행 (WSL): .venv/bin/python -m pytest
"""
import math
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import estimate  # noqa: E402
from companies import normalize  # noqa: E402
from dart_parse import num  # noqa: E402
from evaluate import amounts_in, grade  # noqa: E402
from filters import UNKNOWN, group_of, shrink  # noqa: E402
from match import key_name, similarity, to_hangul  # noqa: E402


# ── 1차 연봉 추정 (estimate.py의 SQL) ─────────────────────────────

def run_estimate(tmp_path, monkeypatch, rows):
    """임시 폴더에 가짜 국민연금 표를 만들고 estimate.main()을 돌려 est 표를 돌려준다."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/processed").mkdir(parents=True)
    (tmp_path / "reports").mkdir()
    con = sqlite3.connect("data/processed/nps.db")
    con.execute("""CREATE TABLE nps_raw (row_id, wkpl_nm, bzowr_no6, styl_cd, intp_cd, intp_nm, sido_cd,
                   sggu_cd, join_stcd, jnngp_cnt, ntc_amt, nw_acqzr_cnt, lss_jnngp_cnt)""")
    con.executemany("INSERT INTO nps_raw VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    estimate.main()
    con = sqlite3.connect("data/processed/nps.db")
    con.row_factory = sqlite3.Row
    out = {r["wkpl_nm"]: dict(r) for r in con.execute("SELECT * FROM est")}
    con.close()
    return out


def site(name, members, amount, joined=1, hired=0, left=0):
    return (name, name, "123456", 1, "620100", "소프트웨어 개발업", "11", "110", joined, members, amount, hired, left)


def test_estimate_formula(tmp_path, monkeypatch):
    # 가입자 100명, 월 고지금액 2,850만 원 → 1인 보험료 28.5만 → ÷ 9.5% = 월 300만 → 연 3,600만
    est = run_estimate(tmp_path, monkeypatch, [site("가나다", 100, 28_500_000, hired=5, left=3)])
    r = est["가나다"]
    assert r["est_monthly"] == pytest.approx(3_000_000)
    assert r["est_annual"] == pytest.approx(36_000_000)
    assert r["cap_ratio"] == pytest.approx(3_000_000 / estimate.CAP)
    assert r["monthly_exit_rate"] == pytest.approx(0.03)
    assert r["monthly_hire_rate"] == pytest.approx(0.05)


def test_estimate_cannot_exceed_cap(tmp_path, monkeypatch):
    # 모두 상한 소득이면 추정 연봉은 상한 × 12 = 7,908만 원에서 멈춘다 (README의 '천장')
    amount = estimate.CAP * estimate.RATE * 50
    r = run_estimate(tmp_path, monkeypatch, [site("천장", 50, amount)])["천장"]
    assert r["cap_ratio"] == pytest.approx(1.0)
    assert r["est_annual"] == pytest.approx(79_080_000)


def test_estimate_filters(tmp_path, monkeypatch):
    est = run_estimate(tmp_path, monkeypatch, [
        site("정상", 10, 10_000_000),
        site("작음", 9, 10_000_000),        # 10명 미만은 표본이 작아 제외
        site("탈퇴", 50, 10_000_000, joined=2),  # 가입 상태가 아니면 제외
        site("고지없음", 50, 0),            # 고지금액 0은 제외
    ])
    assert set(est) == {"정상"}


# ── 회사명 정규화와 DART 매칭 ─────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    ("삼성전자(주)", ("삼성전자", "")),
    ("(주)카카오", ("카카오", "")),
    ("미원상사(주)전주공장", ("미원상사", "전주공장")),
    ("프린테크케이알(화성공장)", ("프린테크케이알", "화성공장")),
    ("삼보미네랄 영월지점", ("삼보미네랄", "영월지점")),
    ("법무법인(율촌)", ("율촌", "")),
])
def test_normalize(raw, expected):
    assert normalize(raw) == expected


def test_to_hangul():
    assert to_hangul("SK하이닉스") == "에스케이하이닉스"
    assert to_hangul("NAVER") == "네이버"


def test_key_name_same_for_both_sources():
    # DART는 'LG화학', 국민연금은 '(주)엘지화학'으로 적혀 있어도 같은 비교 이름이 돼야 매칭된다
    assert key_name("LG화학") == key_name("(주)엘지화학") == "엘지화학"


def test_similarity():
    assert similarity("카카오", "카카오") == 1.0
    assert similarity("한화생명", "한화생명보험") == 0.9   # 한쪽이 다른 쪽에 통째로 들어 있음
    assert similarity("삼성전자", "엘지화학") < 0.85        # 매칭 기준 미달


# ── 업종 묶음과 작은 회사 보정 ───────────────────────────────────

def test_group_of():
    assert group_of("반도체 제조업") == "반도체·전자"      # '제조'보다 반도체가 먼저
    assert group_of("응용 소프트웨어 개발 및 공급업") == "IT·소프트웨어"
    assert group_of("세탁업") == "기타 서비스"
    assert group_of(None) == UNKNOWN
    assert group_of("BIZ_NO미존재사업장") == UNKNOWN


@pytest.mark.parametrize("members, weight", [(10, 0.5), (3, 3 / 13), (19, 19 / 29)])
def test_shrink(members, weight):
    value, w = shrink(5000, members, 3000)
    assert w == pytest.approx(weight)
    assert value == pytest.approx(w * 5000 + (1 - w) * 3000)


# ── DART 숫자 읽기 ───────────────────────────────────────────────

def test_num():
    assert num("1,234") == 1234.0
    for empty in (None, "", "-", "숫자아님"):
        assert math.isnan(num(empty))


# ── 에이전트 채점기: 지어낸 숫자 잡기 ─────────────────────────────

def test_amounts_in():
    assert amounts_in("평균 1억 4,096만 원") == [(14096, 1)]
    assert amounts_in("6,030만 원") == [(6030, 1)]
    assert amounts_in("1.41억 원") == [(14100, 50)]   # 소수로 줄인 금액은 반올림만큼 허용
    assert amounts_in("1억 원 이상") == []            # 기준 표현은 데이터 주장이 아님


def answer(text, tool_result):
    return {"answer": text, "finished": True,
            "trace": [{"tool": "estimate_salary", "args": {"company_key": "카카오|120811"}, "result": tool_result}]}


def test_grade_accepts_grounded_number():
    checks, ungrounded = grade({"expect_key": ["카카오"]},
                               answer("카카오 추정 연봉은 9,800만 원입니다.", {"estimated_salary_manwon": 9800}))
    assert ungrounded == []
    assert all(checks.values())


def test_grade_catches_made_up_number():
    checks, ungrounded = grade({}, answer("카카오 추정 연봉은 1억 2,000만 원입니다.", {"estimated_salary_manwon": 9800}))
    assert ungrounded == [12000]
    assert checks["숫자 근거"] is False
