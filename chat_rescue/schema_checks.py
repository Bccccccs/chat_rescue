"""Strict structural checks for the Windows single-conversation replacement."""
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from .workflow import connect, ident, table_for
from .shards import message_rels, check_paths, database_rels

OPTIONAL_MESSAGE_TABLES={'DeleteInfo','DeleteResInfo','HistoryAddMsgInfo','HistorySysMsgInfo','SendInfo','MessageGroupTimeInfo'}


def _compact(sql):
    return re.sub(r'\s+','',sql).casefold()


def _index_signature(index):
    # SQLite column ordinals vary with physical column order. Names, key order,
    # direction, collation, uniqueness and predicates must still be identical.
    # The two known indexes both require ascending keys in index_xinfo.
    expression = index['expression']
    if expression:
        expression = _compact(re.sub(r'\s+ASC(?=\s*[,\)])', '', expression, flags=re.I))
    return {'unique':index['unique'],'origin':index['origin'],'partial':index['partial'],
            'fields':[tuple(field[1:]) for field in index['fields']],
            'expression':expression}


def _known_metadata_layout(name, shape):
    """Only exact observed native metadata contracts permit physical reordering."""
    if shape is None or shape['triggers'] or shape['foreign_keys']:return False
    if name=='MessageGroupTimeInfo':
        spec={'chatname_id':('INTEGER',0),'group_id':('TEXT',0),'create_time':('INTEGER',0),
              'initial_sort_seq':('INTEGER',0),'birth_time':('INTEGER',0)}
        constraint=''
        keys=[(0,'c',('chatname_id','group_id'),'selected_table(chatname_id,group_id)')]
    elif name=='SessionUnreadListTable_1':
        spec={'username_id':('INTEGER',1),'server_id':('INTEGER',2),'local_id':('INTEGER',0),'create_time':('INTEGER',0)}
        constraint=', CONSTRAINT _NameId_ServerId PRIMARY KEY(username_id, server_id)'
        keys=[(0,'c',('username_id','create_time'),'selected_table(username_id,create_time)'),
              (1,'pk',('username_id','server_id'),None)]
    elif name=='biz_info':
        spec={column:('TEXT',0) for column in ('username','home_url','sync_version','external_info',
              'brand_info','brand_icon_url','brand_list','belong')}
        spec.update({column:('INTEGER',0) for column in ('type','accept_type','child_type','version','brand_flag')})
        spec.update(id=('INTEGER',1),ext_buffer=('BLOB',0))
        constraint='';keys=[]
    else:return False
    if len(shape['columns'])!=len(spec):return False
    declarations=[]
    for column in shape['columns']:
        field,kind,notnull,default,primary,hidden=column
        if (field not in spec or (kind,primary)!=spec[field] or notnull!=0 or default is not None or hidden!=0):return False
        declarations.append(field+' '+kind+(' PRIMARY KEY' if name=='biz_info' and field=='id' else ''))
    # Do not ignore CHECK/COLLATE/ON CONFLICT/generated/STRICT/other constraints.
    if _compact(shape['definition'])!=_compact('('+', '.join(declarations)+constraint+')'):return False
    expected=[]
    for unique,origin,fields,expression in keys:
        expected.append({'unique':unique,'origin':origin,'partial':0,
            'fields':[(field,0,'BINARY',1) for field in fields]+[(None,0,'BINARY',0)],
            'expression':_compact(expression) if expression else None})
    order=lambda item:json.dumps(item,sort_keys=True)
    return sorted((_index_signature(item) for item in shape['indexes']),key=order)==sorted(expected,key=order)


def _metadata_shapes_match(name,left,right):
    return left==right or (_known_metadata_layout(name,left) and _known_metadata_layout(name,right))


def companion_shapes_match(left,right):
    return (set(left)==set(right) and
            all(_metadata_shapes_match(name,left[name],right[name]) for name in left))


def _plain_spacing(sql):
    # Do not rewrite quoted identifiers, literals, operators or comments.
    if sql and re.fullmatch(r'[A-Za-z0-9_(), ]+', sql):
        return re.sub(r' *([(),]) *', r'\1', sql)
    return sql


def _aux_issues(left, right):
    """Use the same anonymous counts for the guard and its explanation."""
    counts = Counter()
    for name in sorted(set(left) | set(right)):
        a, b = left.get(name), right.get(name)
        present = [shape for shape in (a, b) if shape is not None]
        if any(shape['triggers'] for shape in present):
            counts['含触发器'] += 1
        if name == 'MessageGroupTimeInfo' and not all(_known_metadata_layout(name, shape) for shape in present):
            counts['可选表布局不支持'] += 1
        if a is None or b is None:
            if name not in OPTIONAL_MESSAGE_TABLES:
                counts['表清单差异'] += 1
            continue
        if _metadata_shapes_match(name, a, b):
            continue
        if a['columns'] != b['columns']:
            counts['字段差异'] += 1
        elif _plain_spacing(a['definition']) != _plain_spacing(b['definition']):
            counts['定义或约束差异'] += 1
        if a['foreign_keys'] != b['foreign_keys']:
            counts['外键差异'] += 1
        if a['indexes'] != b['indexes']:
            indexes = [[{**item, 'expression': _plain_spacing(item['expression'])}
                        for item in shape['indexes']] for shape in (a, b)]
            if indexes[0] != indexes[1]:
                counts['索引差异'] += 1
    return counts


def _aux_match(left, right):
    return not _aux_issues(left, right)


def _check_aux(left, right, label, rel):
    issues = _aux_issues(left, right)
    if issues:
        reason = '，'.join(f'{category} {count} 张表' for category, count in issues.items())
        raise ValueError(f'{label}：{rel}（{reason}）。请保留结构差异报告，不要删表或改库。')


def _normalized(sql, table):
    sql=re.sub(r'(?<!\w)'+re.escape(table)+r'(?!\w)','selected_table',sql)
    return re.sub(r'\s+',' ',sql).strip()


def table_shape(c, table):
    found=c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
    if not found:return None
    sql=found[0] or ''
    definition=sql[sql.find('('):] if '(' in sql else sql
    indexes=[]
    for item in c.execute('PRAGMA index_list('+ident(table)+')'):
        fields=[tuple(row)[1:] for row in c.execute('PRAGMA index_xinfo('+ident(item['name'])+')')]
        statement=c.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?",(item['name'],)).fetchone()
        raw=statement[0] if statement else None
        expression=re.split(r'\bON\b',raw,maxsplit=1,flags=re.I)[1] if raw else None
        indexes.append({'unique':item['unique'],'origin':item['origin'],'partial':item['partial'],
                        'fields':fields,'expression':_normalized(expression,table) if expression else None})
    return {'columns':[tuple(row)[1:] for row in c.execute('PRAGMA table_xinfo('+ident(table)+')')],
            'definition':_normalized(definition,table),
            'indexes':sorted(indexes,key=lambda item:json.dumps(item,sort_keys=True)),
            'foreign_keys':[tuple(row) for row in c.execute('PRAGMA foreign_key_list('+ident(table)+')')],
            'triggers':[_normalized(row[0] or '',table) for row in c.execute(
                "SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? ORDER BY name",(table,))]}


def _fingerprint(shape):
    return hashlib.sha256(json.dumps(shape,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def replacement_schema_check(source, target, source_peer, target_peer, *, candidate=False):
    """Reject structural drift; target selected tables are recreated then checked.

    Account data, local row IDs, keys, shard counts and metadata *values* are
    deliberately not equated. This check does not claim client visibility.
    """
    source,target=Path(source),Path(target)
    for root in (source,target):check_paths(root,database_rels(root))
    reference=None;source_aux=None;matched=0;source_parts=0;target_parts=0
    for rel in message_rels(source):
        with connect(source/rel) as c:
            shape=table_shape(c,table_for(source_peer))
            if shape is not None:
                if shape['triggers']:raise ValueError('源会话含未支持的触发器，拒绝生成替换候选')
                if reference is None:reference=shape
                elif shape!=reference:raise ValueError('B 各分片的会话字段或索引结构不一致：'+rel)
                source_parts+=1
            aux={row[0]:table_shape(c,row[0]) for row in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'Msg_%'")}
            if source_aux is None:source_aux=aux
            else:
                _check_aux(source_aux, aux, 'B 各分片辅助表结构不一致', rel)
                source_aux.update(aux)
    if reference is None:raise ValueError('B 没有可核对的单聊表结构')
    for rel in message_rels(target):
        with connect(target/rel) as c:
            aux={row[0]:table_shape(c,row[0]) for row in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'Msg_%'")}
            _check_aux(aux, source_aux, 'A/B 消息分片辅助表结构不一致', rel)
            matched+=len(aux)
            shape=table_shape(c,table_for(target_peer))
            if candidate and shape is not None:
                if shape!=reference:raise ValueError('A 候选与 B 的会话字段或索引结构不一致：'+rel)
                target_parts+=1
    if candidate and not target_parts:raise ValueError('A 候选没有已核对的单聊表结构')
    for rel in ('message/message_resource.db','session/session.db','contact/contact.db'):
        shapes=[]
        for root in (source,target):
            with connect(root/rel) as c:
                shapes.append({row[0]:table_shape(c,row[0]) for row in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")})
        if not companion_shapes_match(*shapes):raise ValueError('A/B 辅助库字段或索引结构不一致：'+rel)
        if any(shape['triggers'] for shape in (*shapes[0].values(),*shapes[1].values())):
            raise ValueError('辅助库存在未支持的触发器，拒绝生成候选：'+rel)
        matched+=len(shapes[0])
    return {'state':'matched','phase':'candidate' if candidate else 'before_rebuild',
            'metadata_compatibility':'observed-native-layouts-v1',
            'source_message_shards_checked':source_parts,'target_message_shards_checked':len(message_rels(target)),
            'selected_candidate_tables_checked':target_parts,'auxiliary_tables_checked':matched,
            'message_structure_sha256':_fingerprint(reference),'client_visibility_verified':False}
