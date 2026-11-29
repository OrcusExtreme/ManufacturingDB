"""사람이 읽는 순서(자연 정렬)로 늘어놓는다.

이름 속에 번호가 있는 값 — 조도 측정 위치 '20261124_1R … 20261124_32R', 부품 'DB_Test2 · DB_Test10',
공구 'T9 · T10 · T100' — 을 글자 순서로 정렬하면 '10R, 11R, 1R, 20R, 2R …' 가 된다. 여기서는 이름을
숫자 덩어리와 나머지로 나눠 숫자는 수로(1 < 2 < 10), 나머지는 대소문자 구분 없이 비교한다.

화면의 목록 · 드롭다운 · 표와, 조도 CSV 를 읽는 순서(측정 행 id 순서)가 함께 쓴다.
"""
import re

_DIGITS = re.compile(r"(\d+)")


def _missing(value):
    """None · NaN · NaT · pd.NA · 빈 문자열. 이런 값은 맨 뒤로 보낸다."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    try:
        return bool(value != value)          # NaN · NaT 는 자기 자신과 같지 않다
    except (TypeError, ValueError):          # pd.NA 는 참·거짓을 물으면 TypeError
        return True


def natural_key(value) -> tuple:
    """정렬 키. '…_9R' < '…_10R', 'T9' < 'T10' < 'T100', 'db_test' 와 'DB_Test' 는 같은 자리.

    숫자 덩어리는 수로, 나머지는 casefold 한 글자로 비교한다. 그래도 같으면('01' 과 '1', 'A' 와 'a')
    원래 글자로 비교해 순서가 매번 같게 한다. 빈 값은 맨 뒤다.
    """
    if _missing(value):
        return (1, (), "")
    text = str(value)
    # split 결과는 늘 글자 덩어리로 시작해 글자·숫자가 번갈아 온다 → 같은 자리끼리는 늘 같은 형(str/int)
    chunks = _DIGITS.split(text.casefold())
    return (0, tuple(int(c) if i % 2 else c for i, c in enumerate(chunks)), text)


def natural_sorted(values, key=None):
    """values 를 자연 정렬한 새 목록. key 가 있으면 각 항목에서 비교할 값을 꺼낸다.

    안정 정렬이라 같은 값끼리는 원래 순서를 지킨다.
    """
    if key is None:
        return sorted(values, key=natural_key)
    return sorted(values, key=lambda item: natural_key(key(item)))


def natural_sort_frame(frame, *columns):
    """DataFrame 을 columns 순서로 자연 정렬한다 (안정 정렬). 인덱스는 0 부터 다시 붙인다."""
    if frame is None or len(frame) == 0 or not columns:
        return frame
    data = [frame[c].tolist() for c in columns]
    order = sorted(range(len(frame)), key=lambda i: tuple(natural_key(col[i]) for col in data))
    return frame.iloc[order].reset_index(drop=True)
