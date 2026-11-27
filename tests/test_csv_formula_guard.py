"""Vá nợ RC (Trung bình): tên chiến dịch ký tự lạ lọt lớp chặn công thức CSV."""

import pytest

from app import csv_cell


@pytest.mark.parametrize(
    "value",
    [
        "=1+1",
        "+SUM(A1)",
        "-2+3",
        "@cmd",
        "|calc",
        " =1+1",
        "\t=1+1",
        "\r=1+1",
        "\n=1+1",
        " =HYPERLINK(\"x\")",
        "​=1+1",
        "﻿=1+1",
        "　=1+1",
        "＝1+1",
        "＋A1",
        "＠x",
        "\u0007abc",
    ],
)
def test_risky_cells_are_quoted(value):
    assert csv_cell(value).startswith("'")


@pytest.mark.parametrize("value", ["Tết 2027", "Chiến dịch A", "123", "7200000000000002001", "", None, "a=b", "50%"])
def test_plain_cells_unchanged(value):
    assert csv_cell(value) == ("" if value is None else str(value))
