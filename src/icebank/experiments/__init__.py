"""错峰预约两种班次排序的试行、回退与归属。"""

from .contracts import (
    BASELINE_VARIANT,
    DEFAULT_DOCUMENT,
    DEFAULT_VARIANTS,
    EXPERIMENT_NAME,
    ORDER_MARGIN_FIRST,
    ORDER_VALLEY_FIRST,
    STATUS_ACTIVE,
    STATUS_ROLLED_BACK,
    ExperimentDocument,
    VariantSpec,
)
from .service import ExperimentService, ExperimentTrial, ShiftOrderTrial, TrialDesk

__all__ = [
    'ExperimentTrial', 'ShiftOrderTrial', 'ExperimentService', 'TrialDesk',
    'ExperimentDocument', 'VariantSpec',
    'DEFAULT_DOCUMENT', 'DEFAULT_VARIANTS', 'EXPERIMENT_NAME',
    'ORDER_VALLEY_FIRST', 'ORDER_MARGIN_FIRST', 'BASELINE_VARIANT',
    'STATUS_ACTIVE', 'STATUS_ROLLED_BACK',
]
