"""Application service container for dependency injection."""

from __future__ import annotations

from dataclasses import dataclass

from services.checkpoint_service import CheckpointService
from services.excel_service import ExcelService
from services.logging_service import LoggingService
from services.parser_service import ParserService
from services.playwright_service import PlaywrightService
from services.progress_service import ProgressService
from services.queue_service import QueueService
from services.search_provider import SearchProvider, build_search_provider


@dataclass
class AppContainer:
    """Holds shared service instances for the Flask app lifetime."""

    excel: ExcelService
    parser: ParserService
    playwright: PlaywrightService
    search: SearchProvider
    progress: ProgressService
    checkpoints: CheckpointService
    queue: QueueService


def build_container() -> AppContainer:
    """Construct the application dependency graph."""
    LoggingService.configure()
    excel = ExcelService()
    parser = ParserService()
    playwright = PlaywrightService(parser=parser)
    search = build_search_provider(playwright)
    progress = ProgressService()
    checkpoints = CheckpointService()
    queue = QueueService(
        excel_service=excel,
        playwright_service=playwright,
        progress_service=progress,
        checkpoint_service=checkpoints,
        search_provider=search,
    )
    return AppContainer(
        excel=excel,
        parser=parser,
        playwright=playwright,
        search=search,
        progress=progress,
        checkpoints=checkpoints,
        queue=queue,
    )
