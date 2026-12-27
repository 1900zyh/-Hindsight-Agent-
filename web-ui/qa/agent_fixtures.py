"""Fictional, deliberately interleaved project banks for desktop folder tests."""
from datetime import datetime, timedelta, timezone


_PROJECTS = [
    ('codex-atlas-10aa20bb30cc40dd50ee', '星图项目', '星图', 1284, 6),
    ('coding-agent::星图项目', '星图项目', '星图', 862, 95),
    ('codex-design-system-112233445566778899aa', '设计系统', None, 536, 245),
    ('my-agent', '通用记忆', None, 407, 1490),
    ('dsh-research-bb998877665544332211', '用户研究', None, 263, 3120),
    ('codex-release-notes-fedcba9876543210abcd', '发布记录', '发版手记', 98, 5220),
    ('codex-studio-0123456789abcdef0123', 'codex-studio-0123456789abcdef0123', None, 42, 6240),
    ('archive', '归档资料', None, 0, 0),
]


def agent_banks():
    """Return a fresh /api/banks response with duplicate names across agents."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    banks = []
    for i, (uid, title, alias, count, age) in enumerate(_PROJECTS):
        updated = (now - timedelta(minutes=age)).isoformat()
        bank = dict(bank_id=uid, name=title, fact_count=count, matched_aliases=[],
                    mission='记录项目进展与决策。',
                    created_at=(now - timedelta(days=98 - i * 11)).isoformat(),
                    updated_at=updated, last_document_at=updated if count else None,
                    last_write_at=updated if count else None)
        if alias is not None:
            bank['display_alias'] = alias
        banks.append(bank)
    return dict(banks=banks, total=len(banks), limit=50, offset=0)
