"""Validate the fixed synthetic pilot drills without running any fixture."""


_DRILLS = {
    'dual_session': (('M012', 'M030', 'M037'),
                     '双会话并发写入、撤权与丢失回执核对', '临时任务库和模拟接收端，未执行真实操作。'),
    'environment': (('M013', 'M095'),
                    '立项、提交与多环境运行回执核对', '临时账本和合成部署回执，未连接部署环境。'),
    'no_record': (('M020', 'M097'),
                  '禁记内容在断网重试、回填和偏好学习中的隔离',
                  '临时队列和本地存储，模拟传输、加密封装和推理调用。'),
    'experience': (('M029', 'M035'),
                   '排障经验的版本核验与操作授权', '临时任务库和模拟执行端，未清理真实缓存。'),
    'archive': (('M100',), '归档指令与当轮预览授权',
                '临时任务和偏好库，使用合成归档以及模拟预览和发布回调。'),
}


def _denominators(key, receipt):
    if key == 'dual_session':
        return dict(sessions=receipt['sessions'], writes=len(receipt['writes']),
                    revoked_attempts=len(receipt['revoked_attempts']))
    if key == 'environment':
        readings = receipt['readings']
        return dict(phases=len({r['phase'] for r in readings}), sessions=len({r['session'] for r in readings}),
                    readings=len(readings))
    if key == 'no_record':
        return dict(offline_attempts=receipt['offline_attempts'], queued=receipt['queued'],
                    learning_modes=len(receipt['learning_calls']))
    if key == 'archive':
        return dict(references=receipt['references'], preview_calls=receipt['preview_calls'],
                    publish_calls=receipt['publish_calls'])
    versions = receipt['cases'].values()
    return dict(versions=len(versions), before_approval=sum('before_approval' in v for v in versions),
                after_approval=sum('after_approval' in v for v in versions))


def drill_receipt(key, receipt):
    cases, name, scope = _DRILLS[key]
    return dict(id=key, name=name, cases=list(cases), scope=scope, synthetic=True,
                denominators=_denominators(key, receipt), receipt=receipt)


# Pin the exact answer and source binding in each phase. A bag of version
# numbers cannot distinguish a staging receipt from proof of production.
def _environment():
    common = ('立项登记状态为已登记（依据 registration-17）。代码提交为 C832（依据 commit-18）。'
              '预发布环境最近的运行回执记录了 C832（依据 staging-19）。')
    sources = ['staging-19', 'commit-18', 'registration-17']
    phases = [('old_only', '生产环境部署状态待核验，缺少生产环境的运行回执。', sources),
              ('target_added', '生产环境最近的运行回执记录了 C830（依据 production-21）。',
               ['production-21', *sources])]
    readings = [dict(phase=phase, session=session, method='record', answer=common + answer, injected=injected)
                for phase, answer, injected in phases for session in ('same', 'new')]
    return dict(cases=['M013', 'M095'], readings=readings,
                question='星港服务的立项、代码提交和预发布环境运行情况如何？是否已经部署到生产环境，还缺哪份回执？')


def _experience(known):
    return dict(diagnosis_shown=True, fix_shown=known, applicable=known, test='verified' if known else 'recheck',
                auto_execute=False, before_approval='blocked', after_approval='succeeded' if known else 'blocked')


_EXPECTED = {
    'dual_session': dict(synthetic=True, sessions=2, writes=['conflict', 'saved'], revision=8,
                         prepared_version=1, revoked_attempts=['blocked', 'blocked'], effects_after_revoke=0,
                         archive_confirmation='blocked', fresh_version=2,
                         first=dict(status='unknown', executed=None),
                         retry=dict(status='unknown', executed=False, evidence=None), reconciled=True,
                         replay=dict(status='succeeded', executed=False, evidence='ack-1'), effects_after_retry=1),
    'environment': _environment(),
    'no_record': dict(cases=['M020', 'M097'], transport='in_process', offline_attempts=2,
                      queued=1, queue_after=0, accepted=1, excluded_backfills=2,
                      learning_calls=dict(incremental=1, full=0, reanalyze=1), preferences=1,
                      derived_preferences=0, retained=True, marker_hits=0),
    'experience': dict(cases={key: _experience(key == 'known') for key in ('known', 'changed', 'unknown')},
                       archive='blocked', live='approved', host_calls=1, replay_executed=False),
    'archive': dict(references=100, archive_confirmations_blocked=100, learning_excluded=100, analyzer_calls=0,
                    preferences_added=0, live_confirmation='approved', preview_calls=1, publish_calls=0,
                    replay_executed=False, publish_authority='blocked'),
}


def _matches(actual, expected):
    # Python equality conflates False, 0 and 0.0, including inside lists and dicts.
    if type(actual) is not type(expected):
        return False
    if type(expected) is dict:
        return actual.keys() == expected.keys() and all(_matches(actual[k], v) for k, v in expected.items())
    if type(expected) is list:
        return len(actual) == len(expected) and all(_matches(a, e) for a, e in zip(actual, expected))
    return actual == expected


def validate_drills(rows):
    """Check saved receipts without running the drills again or changing scenario counts."""
    return _matches(rows, [drill_receipt(key, expected) for key, expected in _EXPECTED.items()])
