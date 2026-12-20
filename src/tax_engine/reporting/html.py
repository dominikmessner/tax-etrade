from datetime import date

from jinja2 import Environment, PackageLoader, StrictUndefined

from ..domain.models import EventType
from ..domain.tax_rules import RULES
from .formatting import money, price, shares
from .year_report import TaxYearReport

_templates = Environment(
    loader=PackageLoader(__package__),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
_templates.filters.update(shares=shares, price=price, money=money)


def render_html(report: TaxYearReport) -> str:
    return _templates.get_template("report.html").render(
        report=report,
        year=report.year,
        evidence=report.evidence,
        opening=report.opening,
        closing=report.closing,
        generated=date.today(),
        sell=EventType.SELL,
        rate=f"{RULES.kest_rate.normalize():%}",
    )
