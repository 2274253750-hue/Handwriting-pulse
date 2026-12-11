"""校验学习进步评分卡的输入、证据引用及判定，并与人工金标逐项比对。"""

import re

METRICS = frozenset(('K1', 'K2', 'K3', 'M1', 'M2', 'M3', 'M4', 'R1', 'R2', 'R3'))
HELP = frozenset(('I', 'G', 'H', 'F', '?'))
CONCLUSIONS = frozenset(('进步迹象', '本次首次观察到', '表现持平', '本次表现较弱', '表现不一致', '不可比较'))
FEELINGS = frozenset(('自述好转', '自述持平', '自述变差', '只有当前自述', '未报告'))


def _object(value, path):
    if not isinstance(value, dict):
        raise ValueError(f'{path} 应为 JSON 对象')
    return value


def _list(value, path, *, nonempty=False):
    if not isinstance(value, list) or (nonempty and not value):
        raise ValueError(f'{path} 应为' + ('非空' if nonempty else '') + '数组')
    return value


def _text(value, path):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{path} 应为非空文本')
    return value


def _choice(value, allowed, path):
    if _text(value, path) not in allowed:
        raise ValueError(f'{path} 的值不在允许范围内：{value}')
    return value


def _score(value, path):
    if type(value) in (int, float) and value in (0, 1, 2):
        return value
    if isinstance(value, str) and value in ('U', 'X'):
        return value
    raise ValueError(f'{path} 应为数字 0、1、2 或文本 U、X')


def _unique(key, seen, path):
    if key in seen:
        raise ValueError(f'{path} 重复：{key}')


def _refs(value, allowed, path, *, nonempty=False):
    refs = _list(value, path, nonempty=nonempty)
    seen = set()
    for i, ref in enumerate(refs):
        _choice(ref, allowed, f'{path}[{i}]')
        _unique(ref, seen, path)
        seen.add(ref)
    return seen


def _case_index(case):
    _object(case, '材料')
    _text(case.get('学生'), '学生')
    _text(case.get('目标'), '目标')
    metrics = _refs(case.get('指标'), METRICS, '指标', nonempty=True)
    attempts = {}
    evidence = {}
    for i, attempt in enumerate(_list(case.get('作答'), '作答', nonempty=True)):
        path = f'作答[{i}]'
        _object(attempt, path)
        name = _text(attempt.get('编号'), f'{path}.编号')
        _unique(name, attempts, '作答编号')
        attempts[name] = i
        for j, item in enumerate(_list(attempt.get('证据'), f'{name}.证据')):
            where = f'{name}.证据[{j}]'
            _object(item, where)
            ref = _text(item.get('编号'), f'{where}.编号')
            _unique(ref, evidence, '证据编号')
            evidence[ref] = name
    return metrics, attempts, evidence


def validate_case(case):
    """验证一名学生的评分材料。各次无材料时可将证据写成 []。"""
    _case_index(case)


def _complete(rows, expected, path):
    missing = sorted(expected.difference(rows))
    if missing:
        raise ValueError(f'{path} 缺少项目：{missing}')


def validate_report(case, report):
    """核对字段、作答和引用来源，不代替阅卷员核实证据是否支持判据。"""
    metrics, attempts, evidence = _case_index(case)
    _object(report, '评分结果')
    if report.get('学生') != case['学生']:
        raise ValueError('评分结果的学生与输入不一致')

    index = _object(report.get('证据索引'), '证据索引')
    for ref, excerpt in index.items():
        _choice(ref, evidence, '证据索引编号')
        _text(excerpt, f'证据索引.{ref}')

    scored = set()
    observed = {metric: set() for metric in metrics}
    for i, row in enumerate(_list(report.get('当次'), '当次')):
        path = f'当次[{i}]'
        _object(row, path)
        attempt = _choice(row.get('作答'), attempts, f'{path}.作答')
        metric = _choice(row.get('指标'), metrics, f'{path}.指标')
        key = (attempt, metric)
        _unique(key, scored, '当次的作答与指标')
        scored.add(key)
        score = _score(row.get('判定'), f'{path}.判定')
        if score not in ('U', 'X'):
            observed[metric].add(attempt)
        _choice(row.get('帮助'), HELP, f'{path}.帮助')
        _text(row.get('理由'), f'{path}.理由')
        refs = _refs(row.get('证据'), index, f'{path}.证据', nonempty=score not in ('U', 'X'))
        for ref in refs:
            owner = evidence[ref]
            if owner != attempt and (metric != 'M4' or attempts[owner] > attempts[attempt]):
                raise ValueError(f'{path} 无法使用作答 {owner} 的证据 {ref}')
        if metric == 'M4' and score not in ('U', 'X') and not any(evidence[ref] == attempt for ref in refs):
            raise ValueError(f'{path} 的迁移判定缺少当前作答的证据')
    _complete(scored, {(a, m) for a in attempts for m in metrics}, '当次')

    compared = set()
    for i, row in enumerate(_list(report.get('跨次'), '跨次')):
        path = f'跨次[{i}]'
        _object(row, path)
        metric = _choice(row.get('指标'), metrics, f'{path}.指标')
        _unique(metric, compared, '跨次指标')
        compared.add(metric)
        conclusion = _choice(row.get('结论'), CONCLUSIONS, f'{path}.结论')
        based_on = _refs(row.get('比较作答'), attempts, f'{path}.比较作答', nonempty=True)
        refs = _refs(row.get('证据'), index, f'{path}.证据')
        cited_observations = based_on & observed[metric] & {evidence[ref] for ref in refs}
        if conclusion == '本次首次观察到' and not cited_observations:
            raise ValueError(f'{path} 声称观察到表现，但缺少有效作答的证据')
        if conclusion not in ('本次首次观察到', '不可比较') and len(cited_observations) < 2:
            raise ValueError(f'{path} 的跨次变化需要至少两次可判作答及其证据')
        _text(row.get('理由'), f'{path}.理由')
        _text(row.get('后续验证'), f'{path}.后续验证')
    _complete(compared, metrics, '跨次')

    for i, row in enumerate(_list(report.get('感受自述'), '感受自述')):
        path = f'感受自述[{i}]'
        _object(row, path)
        scope = _text(row.get('范围'), f'{path}.范围')
        # 范围也可用自然语言描述（如“本堂课内”）；独立出现的作答编号不能凭空新增。
        if scope not in attempts and re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*\d+', scope):
            raise ValueError(f'{path}.范围 包含未知作答 {scope}')
        feeling = _choice(row.get('结论'), FEELINGS, f'{path}.结论')
        _refs(row.get('证据'), index, f'{path}.证据', nonempty=feeling != '未报告')
    for i, item in enumerate(_list(report.get('复核'), '复核')):
        path = f'复核[{i}]'
        if isinstance(item, str):
            _text(item, path)
        else:
            _object(item, path)
            if not item:
                raise ValueError(f'{path} 不能为空对象')
            if '证据' in item:
                _refs(item['证据'], index, f'{path}.证据')
            if '作答' in item:
                _choice(item['作答'], attempts, f'{path}.作答')


def _calibration_rows(document, section, label):
    _object(document, label)
    rows = {}
    for i, row in enumerate(_list(document.get(section), f'{label}.{section}')):
        path = f'{label}.{section}[{i}]'
        _object(row, path)
        metric = _choice(row.get('指标'), METRICS, f'{path}.指标')
        if section == '当次':
            attempt = _text(row.get('作答'), f'{path}.作答')
            _score(row.get('判定'), f'{path}.判定')
            _choice(row.get('帮助'), HELP, f'{path}.帮助')
            key = (attempt, metric)
        else:
            _choice(row.get('结论'), CONCLUSIONS, f'{path}.结论')
            key = (metric,)
        _unique(key, rows, f'{label}.{section}')
        rows[key] = row
    return rows


def calibration(report, expected):
    """逐字段核对金标指定的判断，忽略行顺序、自由文本理由与证据措辞。"""
    checks = []
    for section, fields in (('当次', ('判定', '帮助')), ('跨次', ('结论',))):
        actual_rows = _calibration_rows(report, section, '报告')
        gold_rows = _calibration_rows(expected, section, '金标')
        for key, gold in gold_rows.items():
            actual_row = actual_rows.get(key, {})
            for field in fields:
                expected_value = gold[field]
                actual_value = actual_row.get(field)
                check = {'section': section, 'metric': key[-1], 'field': field,
                         'expected': expected_value, 'actual': actual_value, 'match': actual_value == expected_value}
                if section == '当次':
                    check['attempt'] = key[0]
                checks.append(check)
    if not checks:
        raise ValueError('金标没有可比对的判定或跨次结论')
    return {'matched': sum(c['match'] for c in checks), 'total': len(checks), 'checks': checks}
