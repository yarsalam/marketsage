from __future__ import annotations

import pytest

from scripts.research.build_total_return import (
    TotalReturnBasisError, build_total_return,
)


def test_adjusted_close_alone_cannot_be_published_as_total_return(tmp_path):
    adjusted = tmp_path / "adjusted_close.csv"
    adjusted.write_text("date,adjusted_close\n2024-01-01,100\n", encoding="utf-8")
    output = tmp_path / "total_return.csv"
    with pytest.raises(TotalReturnBasisError, match="adjusted-close performance as Total Return"):
        build_total_return(adjusted, output)
    assert not output.exists()
