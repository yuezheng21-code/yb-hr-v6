"""Draft management review policy. No employee, compensation, or skill mutations.

This module describes a rubric, not a personnel decision engine. Actual scope,
confirmed evidence and reviewer authorization are required by the calling service.
"""
from decimal import Decimal, ROUND_HALF_UP

POLICY_VERSION = 'management-review-draft-1'
# Canonical HR grade labels, from backend/seed/init_data.py. Game titles are not HR titles.
_ROWS = {
    'P4': ('组长', '班组', '现场交接、排班、安全、质量、异常处置', (25,25,10,10,25,5)),
    'P5': ('高级组长', '多班组/工序', '跨组支援、异常闭环、现场改善、替班', (25,20,15,10,25,5)),
    'P6': ('主管', '单仓', '人力计划、仓库KPI、成本控制、工时核验', (20,20,20,15,20,5)),
    'P7': ('高级主管', '多仓/项目', '跨仓调度、资源优化、项目改善、履约', (20,15,25,20,15,5)),
    'P8': ('区域经理', '区域', '客户管理、区域利润、风险与人才梯队', (15,15,30,20,15,5)),
    'P9': ('运营负责人', '全运营体系', '经营计划、现金与风险协同、组织与战略执行', (15,15,30,15,15,10)),
}
DIMENSIONS = ('delivery','quality_safety','cost','customer','people','improvement')
GRADES = frozenset(_ROWS)


def rubric(grade):
    if grade not in GRADES:
        raise ValueError('unsupported HR grade')
    title, scope, competency, weights = _ROWS[grade]
    return {'version': POLICY_VERSION, 'grade': grade, 'title': title,
            'typical_scope': scope, 'assessment_focus': competency,
            'weights': dict(zip(DIMENSIONS, weights))}


def summarize_review(grade, ratings, evidence_refs):
    """Arithmetic of *human-entered* dimension ratings only.

    Inputs are not raw game scores, model predictions or rankings. Missing or
    unconfirmed evidence must stay missing (None), not become a zero or be
    redistributed. Evidence references are opaque IDs; caller must resolve them
    against the employee's frozen authorized assignment scope and period.
    No result here is a grade change or approval.
    """
    weights = rubric(grade)['weights']
    if not isinstance(ratings, dict) or set(ratings) != set(DIMENSIONS):
        raise ValueError('all rubric dimensions required')
    if not isinstance(evidence_refs, dict) or set(evidence_refs) != set(DIMENSIONS):
        raise ValueError('all evidence fields required')
    missing = []
    for key in DIMENSIONS:
        val, refs = ratings[key], evidence_refs[key]
        if not isinstance(refs, list) or any(not isinstance(r,str) or not r.strip() or len(r)>200 for r in refs):
            raise ValueError('invalid evidence references')
        if val is not None and (type(val) is not int or not 0 <= val <= 100):
            raise ValueError('invalid human rating')
        if val is None or not refs:
            missing.append(key)
    total = None if missing else str((sum(Decimal(ratings[k])*weights[k] for k in DIMENSIONS)/100).quantize(Decimal('0.1'),rounding=ROUND_HALF_UP))
    return {'policy_version': POLICY_VERSION, 'grade_snapshot': grade,
            'weighted_summary': total, 'missing_dimensions': missing,
            'state': 'incomplete' if missing else 'draft_for_human_review'}
