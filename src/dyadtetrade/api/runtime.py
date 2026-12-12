"""The paper ledger and execution monitor belong to the same API process."""

from dyadtetrade.modules.paper_trading import PaperTradingService
from dyadtetrade.trading.client import TradingEngineClient

paper_service = PaperTradingService()
trading_engine_client = TradingEngineClient(paper_status=paper_service.execution_snapshot)
