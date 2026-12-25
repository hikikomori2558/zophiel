from __future__ import annotations

from dataclasses import dataclass

from scraper_orchestration.parsers.amass_enum import AmassRecord, AmassWorker
from scraper_orchestration.parsers.bbot_scan import BbotRecord, BbotWorker
from scraper_orchestration.parsers.company_profile import (
    CompanyProfileRecord,
    CompanyProfileScraper,
)
from scraper_orchestration.parsers.heavy_recon import (
    GowitnessRecord,
    GowitnessWorker,
    PhotonRecord,
    PhotonWorker,
    TruffleHogRecord,
    TruffleHogWorker,
)
from scraper_orchestration.parsers.ivre_query import IvreQueryWorker, IvreRecord
from scraper_orchestration.parsers.maigret_lookup import MaigretRecord, MaigretWorker
from scraper_orchestration.parsers.masscan_scan import MasscanRecord, MasscanWorker
from scraper_orchestration.parsers.nettacker_scan import NettackerRecord, NettackerWorker
from scraper_orchestration.parsers.nuclei_scan import NucleiRecord, NucleiWorker
from scraper_orchestration.parsers.osint_lookups import (
    FavFreakRecord,
    FavFreakWorker,
    HoleheRecord,
    HoleheWorker,
    IgnorantRecord,
    IgnorantWorker,
    ToutatisRecord,
    ToutatisWorker,
)
from scraper_orchestration.parsers.regional_source import (
    RegionalSourceRecord,
    RegionalSourceWorker,
)
from scraper_orchestration.parsers.sherlock_lookup import SherlockRecord, SherlockWorker
from scraper_orchestration.parsers.spiderfoot_scan import SpiderFootRecord, SpiderFootWorker
from scraper_orchestration.parsers.zgrab2_grab import ZGrab2Record, ZGrab2Worker
from scraper_orchestration.parsers.zmap_scan import ZMapRecord, ZMapWorker
from scraper_orchestration.resilience.target_authorization import TargetAuthorizer
from scraper_orchestration.storage.artifacts import ArtifactStoreBackend
from scraper_orchestration.transport.redis_queue import RedisOutputQueue
from scraper_orchestration.worker.base import BaseScraperWorker
from scraper_orchestration.worker.tool_base import ToolInvocationWorker


@dataclass(frozen=True)
class ParserSpec:
    parser_type: str
    worker_cls: type[BaseScraperWorker]
    result_model: type


PARSER_REGISTRY: dict[str, ParserSpec] = {
    "regional_source": ParserSpec(
        parser_type="regional_source",
        worker_cls=RegionalSourceWorker,
        result_model=RegionalSourceRecord,
    ),
    "company_profile": ParserSpec(
        parser_type="company_profile",
        worker_cls=CompanyProfileScraper,
        result_model=CompanyProfileRecord,
    ),
    "sherlock_lookup": ParserSpec(
        parser_type="sherlock_lookup",
        worker_cls=SherlockWorker,
        result_model=SherlockRecord,
    ),
    "maigret_lookup": ParserSpec(
        parser_type="maigret_lookup",
        worker_cls=MaigretWorker,
        result_model=MaigretRecord,
    ),
    "spiderfoot_scan": ParserSpec(
        parser_type="spiderfoot_scan",
        worker_cls=SpiderFootWorker,
        result_model=SpiderFootRecord,
    ),
    "nuclei_scan": ParserSpec(
        parser_type="nuclei_scan",
        worker_cls=NucleiWorker,
        result_model=NucleiRecord,
    ),
    "bbot_scan": ParserSpec(
        parser_type="bbot_scan",
        worker_cls=BbotWorker,
        result_model=BbotRecord,
    ),
    "amass_enum": ParserSpec(
        parser_type="amass_enum",
        worker_cls=AmassWorker,
        result_model=AmassRecord,
    ),
    "nettacker_scan": ParserSpec(
        parser_type="nettacker_scan",
        worker_cls=NettackerWorker,
        result_model=NettackerRecord,
    ),
    "zgrab2_grab": ParserSpec(
        parser_type="zgrab2_grab",
        worker_cls=ZGrab2Worker,
        result_model=ZGrab2Record,
    ),
    "masscan_scan": ParserSpec(
        parser_type="masscan_scan",
        worker_cls=MasscanWorker,
        result_model=MasscanRecord,
    ),
    "zmap_scan": ParserSpec(
        parser_type="zmap_scan",
        worker_cls=ZMapWorker,
        result_model=ZMapRecord,
    ),
    "ivre_query": ParserSpec(
        parser_type="ivre_query",
        worker_cls=IvreQueryWorker,
        result_model=IvreRecord,
    ),
    "holehe_email_lookup": ParserSpec(
        parser_type="holehe_email_lookup",
        worker_cls=HoleheWorker,
        result_model=HoleheRecord,
    ),
    "ignorant_phone_lookup": ParserSpec(
        parser_type="ignorant_phone_lookup",
        worker_cls=IgnorantWorker,
        result_model=IgnorantRecord,
    ),
    "toutatis_instagram_lookup": ParserSpec(
        parser_type="toutatis_instagram_lookup",
        worker_cls=ToutatisWorker,
        result_model=ToutatisRecord,
    ),
    "favfreak_favicon_scan": ParserSpec(
        parser_type="favfreak_favicon_scan",
        worker_cls=FavFreakWorker,
        result_model=FavFreakRecord,
    ),
    "photon_crawl": ParserSpec(
        parser_type="photon_crawl",
        worker_cls=PhotonWorker,
        result_model=PhotonRecord,
    ),
    "gowitness_capture": ParserSpec(
        parser_type="gowitness_capture",
        worker_cls=GowitnessWorker,
        result_model=GowitnessRecord,
    ),
    "trufflehog_repository_scan": ParserSpec(
        parser_type="trufflehog_repository_scan",
        worker_cls=TruffleHogWorker,
        result_model=TruffleHogRecord,
    ),
}


def build_worker(
    *,
    parser_type: str,
    output_queue: RedisOutputQueue,
    max_retries: int,
    target_authorizer: TargetAuthorizer | None = None,
    artifact_store: ArtifactStoreBackend | None = None,
) -> BaseScraperWorker:
    try:
        spec = PARSER_REGISTRY[parser_type]
    except KeyError as exc:
        known = ", ".join(sorted(PARSER_REGISTRY))
        raise ValueError(
            f"Unknown parser type {parser_type!r}. Known parser types: {known}"
        ) from exc
    kwargs = {"artifact_store": artifact_store}
    if issubclass(spec.worker_cls, ToolInvocationWorker):
        # В production-среде я сохраняю запрет по умолчанию, даже если вызывающая
        # сторона явно не передала объект авторизации со списком разрешений.
        kwargs["target_authorizer"] = target_authorizer or TargetAuthorizer()
    return spec.worker_cls(
        spec.parser_type,
        output_queue,
        result_model=spec.result_model,
        max_retries=max_retries,
        **kwargs,
    )
