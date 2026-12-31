"""Total revenue when Yahoo leaves it out of the income statement."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from copinance_os.data.providers.yfinance import YFinanceFundamentalProvider
from copinance_os.domain.models.market.fundamentals import StockFundamentals

pytestmark = pytest.mark.unit


async def _fundamentals(rows: dict[str, float]) -> StockFundamentals:
    income = pd.DataFrame({pd.Timestamp("2026-09-30"): rows})
    ticker = SimpleNamespace(
        info={"longName": "Example"},
        financials=income,
        balance_sheet=pd.DataFrame({pd.Timestamp("2026-09-30"): {"Total Assets": 500.0}}),
        cashflow=pd.DataFrame(),
    )
    with patch("copinance_os.data.providers.yfinance.yf.Ticker", return_value=ticker):
        provider = YFinanceFundamentalProvider()
        return await provider.get_detailed_fundamentals("EXMP", periods=1, period_type="annual")


@pytest.mark.asyncio
async def test_missing_revenue_is_gross_profit_plus_cost_of_revenue() -> None:
    result = await _fundamentals(
        {"Gross Profit": 40.0, "Cost Of Revenue": 60.0, "Operating Revenue": 130.0}
    )

    statement = result.income_statements[0]
    assert statement.total_revenue == Decimal("100")
    assert statement.metadata["total_revenue_source"] == "gross_profit + cost_of_revenue"
    assert result.ratios is not None
    assert result.ratios.gross_margin == Decimal("40")


@pytest.mark.asyncio
async def test_reported_revenue_is_kept() -> None:
    result = await _fundamentals(
        {"Total Revenue": 101.0, "Gross Profit": 40.0, "Cost Of Revenue": 60.0}
    )

    statement = result.income_statements[0]
    assert statement.total_revenue == Decimal("101")
    assert "total_revenue_source" not in statement.metadata


@pytest.mark.asyncio
async def test_revenue_stays_unknown_without_both_parts() -> None:
    result = await _fundamentals({"Operating Revenue": 130.0, "Gross Profit": 40.0})

    assert result.income_statements[0].total_revenue is None
