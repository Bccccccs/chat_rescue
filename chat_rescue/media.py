"""Version negotiation for explicit Windows media experiments.

Layout checks and byte comparisons are offline evidence, never client playback
evidence. Version 5 deliberately cannot be read by the old Windows desktop.
"""
WINDOWS_MEDIA = 'windows-media-layout-v1'
WINDOWS_VOICE_SHARDS = 'windows-voice-shards-v1'
WINDOWS_VOICE_INVENTORY = 'windows-voice-nonzero-inventory-v1'
WINDOWS_VOICE = 'windows-voice-silk-layout-v1'
WINDOWS_ATTACHMENTS = 'windows-attachments-layout-v1'
WINDOWS_CONTAINERS = 'windows-media-containers-v1'
WINDOWS_SKIP_FORMATS = 'windows-skip-unsupported-media-v1'
WINDOWS_SKIP_UNAVAILABLE = 'windows-skip-unavailable-media-v1'
WINDOWS_SKIP_STATES = 'windows-skip-unsupported-attachment-state-v1'
WINDOWS_FILE_METADATA = 'windows-skip-file-metadata-v1'
WINDOWS_LARGE_ATTACHMENTS = 'windows-attachments-8gib-v1'


def windows_capabilities(voice=False, attachments=False):
    if not (voice or attachments):
        raise ValueError('Windows 媒体模式必须显式选择语音或附件')
    return [WINDOWS_MEDIA, WINDOWS_CONTAINERS, WINDOWS_SKIP_UNAVAILABLE] + ([WINDOWS_VOICE, WINDOWS_VOICE_SHARDS, WINDOWS_VOICE_INVENTORY] if voice else []) + ([WINDOWS_ATTACHMENTS, WINDOWS_SKIP_FORMATS, WINDOWS_SKIP_STATES] if attachments else [])


def windows_options(value):
    caps = value.get('capabilities', [])
    voice, attachments = WINDOWS_VOICE in caps, WINDOWS_ATTACHMENTS in caps
    expected = windows_capabilities(voice, attachments)
    if attachments and WINDOWS_FILE_METADATA in caps:
        expected.append(WINDOWS_FILE_METADATA)
    if attachments and WINDOWS_LARGE_ATTACHMENTS in caps:
        expected.append(WINDOWS_LARGE_ATTACHMENTS)
    if value.get('version') != 5 or caps != expected:
        raise ValueError('Windows 媒体能力或版本不受支持')
    return {'include_voice': voice, 'include_attachments': attachments}


def format_for(profile, voice=False, attachments=False):
    from .workflow import WINDOWS_PROFILES
    from .voice import CAPABILITY as VOICE
    from .attachments import CAPABILITY as ATTACHMENTS
    if profile in WINDOWS_PROFILES and (voice or attachments):
        return 5, windows_capabilities(voice, attachments)
    return (3 if attachments else 2 if voice else 1,
            ([VOICE] if voice else []) + ([ATTACHMENTS] if attachments else []))


def _voice_timestamp(c):
    """Read the optional Windows watermark without using it for voice routing."""
    import re
    tables = dict(c.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'"))
    if set(tables) not in ({'VoiceInfo', 'Name2Id'}, {'VoiceInfo', 'Name2Id', 'TimeStamp'}):
        raise ValueError('Windows 语音库存在未适配表，拒绝猜测关联')
    if c.execute("SELECT 1 FROM sqlite_master WHERE type IN ('view','trigger')").fetchone():
        raise ValueError('Windows 语音库存在未适配视图或触发器')
    if 'TimeStamp' not in tables:
        return None

    # PRAGMA alone does not expose CHECK, COLLATE, STRICT or conflict clauses.
    identifier = r'(?:timestamp|"timestamp"|`timestamp`|\[timestamp\])'
    declaration = rf'CREATE\s+TABLE\s+{identifier}\s*\(\s*{identifier}\s+INTEGER\s*\)\s*'
    if (not re.fullmatch(declaration, tables['TimeStamp'] or '', re.I | re.ASCII)
            or [tuple(row)[1:] for row in c.execute('PRAGMA table_xinfo(TimeStamp)')]
            != [('timestamp', 'INTEGER', 0, None, 0, 0)]
            or c.execute('PRAGMA foreign_key_list(TimeStamp)').fetchone()
            or c.execute('PRAGMA index_list(TimeStamp)').fetchone()):
        raise ValueError('Windows 语音库 TimeStamp 表结构尚未适配')
    rows = c.execute('SELECT timestamp FROM TimeStamp LIMIT 2').fetchall()
    if len(rows) != 1 or type(rows[0][0]) is not int or rows[0][0] <= 0:
        raise ValueError('Windows 语音库 TimeStamp 应仅有一行正整数')
    return rows[0][0]


def check_voice_layout(root):
    """Return each shard's verified core schema and optional read-only watermark."""
    from pathlib import Path
    import re
    from .workflow import connect, ident
    from .voice import VOICE_COLUMNS, schema, single_media
    from .schema_checks import table_shape
    layouts = {}
    for rel in single_media(root):
        with connect(Path(root)/rel) as c:
            schema(c)
            timestamp = _voice_timestamp(c)
            for table,columns in (('VoiceInfo',VOICE_COLUMNS),('Name2Id',[('user_name','TEXT')])):
                definition=c.execute('SELECT sql FROM sqlite_master WHERE type=\'table\' AND name=?',(table,)).fetchone()[0]
                if re.search(r'\b(CHECK|COLLATE|GENERATED|REFERENCES|WITHOUT|STRICT|UNIQUE)\b',definition,re.I):
                    raise ValueError('Windows 语音库存在未适配约束')
                expected=[(name,kind,0,"'0'" if name=='data_index' else None,1 if table=='Name2Id' else 0,0) for name,kind in columns]
                if [tuple(row)[1:] for row in c.execute('PRAGMA table_xinfo('+table+')')]!=expected:
                    raise ValueError('Windows 语音库约束或默认值尚未适配')
                if c.execute('PRAGMA foreign_key_list('+table+')').fetchone():
                    raise ValueError('Windows 语音库存在未适配外键')
            indexes=[]
            for row in c.execute('PRAGMA index_list(VoiceInfo)'):
                fields=[(item[2],item[3],item[4]) for item in c.execute('PRAGMA index_xinfo('+ident(row[1])+')') if item[5]]
                indexes.append((row[2],row[4],fields))
            expected=[(1,0,[(name,0,'BINARY') for name in ('chat_name_id','create_time','local_id','data_index')]),
                      (0,0,[(name,0,'BINARY') for name in ('chat_name_id','svr_id')])]
            if sorted(indexes)!=sorted(expected):
                raise ValueError('Windows 语音库索引尚未适配')
            if [tuple(row)[2:] for row in c.execute('PRAGMA index_list(Name2Id)')] != [(1, 'pk', 0)]:
                raise ValueError('Windows 语音库 Name2Id 索引尚未适配')
            layouts[rel] = {'core': [table_shape(c, name) for name in ('VoiceInfo', 'Name2Id')],
                            'timestamp': timestamp}
    return layouts
