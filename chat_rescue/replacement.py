"""Windows B-to-A conversation rebuild, prepared entirely in private copies."""
import json
import platform
import shutil
import sqlite3
from pathlib import Path
from . import operations as ops
from .cipher import encrypt_database
from .workflow import (connect, write_connect, ident, table_for, digest, private_json,
                       plain_profile, WINDOWS_PROFILES, WINDOWS_PARTICIPANT_PROFILE, save_chat)
from .shards import database_rels, message_rels, mutable_rels
from .schema_checks import replacement_schema_check
from .routing import routing_inventory, routed_restore
from .voice import single_media
from .media import format_for, check_voice_layout

MODE = 'replace-a-from-b'


def replacement_base(exported, output, owner, peer, *, include_voice=False):
    """Clear only the selected chat in a new derived copy; retain immutable export."""
    output = ops.fresh(output)
    for rel in (*database_rels(exported), *(single_media(exported) if include_voice else ())):
        dest = output / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(exported) / rel, dest)
    if include_voice:
        from .voice import schema
        for rel in single_media(output):
            with write_connect(output / rel) as c:
                schema(c)
                c.execute('DELETE FROM VoiceInfo WHERE chat_name_id IN '
                          '(SELECT rowid FROM Name2Id WHERE user_name=?)', (peer,))
    removed = 0
    table = table_for(peer)
    for rel in message_rels(output):
        with write_connect(output / rel) as c:
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                removed += c.execute('SELECT count(*) FROM ' + ident(table)).fetchone()[0]
                c.execute('DROP TABLE ' + ident(table))
    with write_connect(output / 'message/message_resource.db') as c:
        c.execute('DELETE FROM MessageResourceDetail WHERE message_id IN '
                  '(SELECT r.message_id FROM MessageResourceInfo r JOIN ChatName2Id ch '
                  'ON ch.rowid=r.chat_id WHERE ch.user_name=?)', (peer,))
        c.execute('DELETE FROM MessageResourceInfo WHERE chat_id IN '
                  '(SELECT rowid FROM ChatName2Id WHERE user_name=?)', (peer,))
    # Keep A's draft while allowing the source's last imported message to rebuild
    # the visible preview. Never copy B's draft into A.
    with write_connect(output / 'session/session.db') as c:
        old = c.execute('SELECT draft FROM SessionTable WHERE username=?', (peer,)).fetchone()
        c.execute('DELETE FROM SessionTable WHERE username=?', (peer,))
    private_json(output / 'direction-profile.json', {'version': 1, 'direction_profile': WINDOWS_PARTICIPANT_PROFILE})
    return removed, old[0] if old else ''


def make_replace_plan(a, b, output, *, include_voice=False, include_attachments=False, progress=None):
    def stage(name):
        if progress:
            progress(name)
    if platform.system() != 'Windows':
        raise ValueError('单会话替换预览目前仅提供 Windows 实验版')
    ops.supported_host(); ops.ensure_closed()
    if a['owner'] == b['owner'] or Path(a['root']).resolve() == Path(b['root']).resolve():
        raise ValueError('A 和 B 必须是两个不同账号及独立目录')
    output = Path(output).resolve()
    accounts = {'A': a, 'B': b}
    for item in accounts.values():
        ops.check_owner(item['root'], item['owner'])
        root = Path(item['root']).resolve(strict=True)
        protected = root.parent if include_attachments else root
        if output.is_relative_to(protected) or protected.is_relative_to(output):
            raise ValueError('计划目录必须位于微信数据库目录之外')
    output = ops.fresh(output)
    reports, nicknames = {}, {}
    # B is the sole message source. Never validate A as an outgoing bundle.
    for slot in ('B', 'A'):
        stage('backup_' + slot)
        item = accounts[slot]
        plain = output / (slot + '-plain')
        ops.export_root(item['root'], item['keys'], plain, include_voice=include_voice, include_attachments=include_attachments)
        reports[slot] = json.loads((plain / 'export-report.json').read_text(encoding='utf-8'))
        if plain_profile(plain) not in WINDOWS_PROFILES:
            raise ValueError('单向重建需要双方配套 Windows 取钥回执，不能使用 legacy 配置')
        with connect(plain / 'contact/contact.db') as c:
            row = c.execute('SELECT nick_name FROM contact WHERE username=?', (item['owner'],)).fetchone()
            if row is None:
                raise ValueError('无法核对本次账号身份')
            nicknames[slot] = row[0] or '昵称未设置'
    if include_voice:
        target_layouts = check_voice_layout(output/'A-plain')
        source_layouts = check_voice_layout(output/'B-plain')
        layouts = [entry['core'] for side in (target_layouts, source_layouts) for entry in side.values()]
        if any(layout != layouts[0] for layout in layouts[1:]):raise ValueError('A/B Windows 语音库字段或索引不同，未生成候选')
    stage('structure')
    try:
        structure_before=replacement_schema_check(output/'B-plain',output/'A-plain',a['owner'],b['owner'])
    except ValueError as error:
        try:
            from .schema_audit import inspect_pair
            details=inspect_pair(output/'A-plain',output/'B-plain',a['owner'],b['owner'])
            report_path=output/'schema-diff.json';private_json(report_path,details)
            explanation='；结构差异报告：'+str(report_path)
        except (OSError,ValueError,RuntimeError,KeyError,TypeError,sqlite3.Error) as diagnostic_error:
            explanation='；结构报告未生成：'+type(diagnostic_error).__name__
        raise ValueError(str(error)+explanation) from None
    stage('routing')
    routing=routing_inventory(output/'A-plain',a['owner'],b['owner'])
    stage('messages')
    source = save_chat(output / 'B-plain', b['owner'], a['owner'], output / 'B-chat',
                       exclude_system_messages=True, participant_identity_layout=True,
                       include_voice=include_voice,include_attachments=include_attachments,progress=progress)
    stage('candidate')
    from .voice import target_routing
    voice_routing = target_routing(output/'A-plain',b['owner'],allow_unavailable=True) if include_voice else None
    removed, draft = replacement_base(output / 'A-plain', output / 'replacement-base', a['owner'], b['owner'],include_voice=include_voice)
    directory = ops.fresh(output / 'A-plan')
    result = routed_restore(output / 'B-chat', output / 'replacement-base', a['owner'], directory / 'recovered-plain',routing,
        include_voice=include_voice,include_attachments=include_attachments,
        target_asset_root=Path(a['root']).resolve().parent if include_attachments else None,voice_routing=voice_routing)
    with write_connect(directory / 'recovered-plain/session/session.db') as c:
        c.execute('UPDATE SessionTable SET draft=? WHERE username=?', (draft, b['owner']))
        if source['excluded_system_messages'] or source['excluded_missing_server_id']:
            c.execute("UPDATE SessionTable SET summary='' WHERE username=?", (b['owner'],))
    result.update(mode=MODE, removed=removed, excluded_system_messages=source['excluded_system_messages'],
                  excluded_missing_server_id=source['excluded_missing_server_id'])
    stage('verify')
    if include_voice:
        if check_voice_layout(directory/'recovered-plain') != target_layouts:
            raise ValueError('目标语音库结构或 TimeStamp 在候选中改变，拒绝继续')
        media_targets=single_media(output/'A-plain')
        result['voice_shard_routing'] = {
            'method': ('unavailable-no-existing-media' if not media_targets else 'single-existing-media'
                       if len(media_targets)==1 else 'original-target-voice-associations'),
            'target_media_shards': list(media_targets)}
    if include_voice or include_attachments:
        result.update(media_experimental=True,client_media_verified=False,phone_verified=False)
    result['structure_before_rebuild']=structure_before
    result['structure_check']=replacement_schema_check(output/'B-plain',directory/'recovered-plain',
        a['owner'],b['owner'],candidate=True)
    writes=(*mutable_rels(a['root']), *(single_media(a['root']) if include_voice else ()))
    for rel in writes:
        with connect(directory / 'recovered-plain' / rel) as c:
            if [tuple(r) for r in c.execute('PRAGMA integrity_check')] != [('ok',)]:
                raise ValueError('替换候选完整性检查失败')
        encrypt_database(directory / 'recovered-plain' / rel, directory / 'candidates' / rel,
                         Path(a['root']) / rel, a['keys'])
    version,caps=format_for(WINDOWS_PARTICIPANT_PROFILE,include_voice,include_attachments)
    if include_attachments:
        ops.add_attachment_capabilities(caps, result)
    plan = {'version': version, 'target_root': str(Path(a['root']).resolve()), 'target_owner': a['owner'],
            'originals': reports['A']['originals'], 'candidates': {r: digest(directory / 'candidates' / r)
            for r in writes}, 'report': result}
    if version==5:
        plan.update(capabilities=caps,read_set=list(ops.inspection_files(a['root'],include_voice)),write_set=list(writes))
    if include_attachments:
        plan['assets']=result['assets']
        from .attachments import validate_plan
        validate_plan(plan)
        candidates=directory/'recovered-plain/attachment-candidates'
        if candidates.exists():shutil.move(str(candidates),directory/'attachment-candidates')
    private_json(directory / 'plan.json', plan)
    private_json(directory / 'preview.json', result)
    ops.ensure_closed()
    for slot, item in accounts.items():
        if ops.state(item['root'],include_voice) != reports[slot]['originals']:
            raise ValueError('预览期间账号库发生变化，请保留任务并重新生成')
    # A new coordinator version makes older desktop builds refuse this destructive
    # mode instead of displaying it as an ordinary additive sync preview.
    from .sync import replacement_capabilities
    manifest = {'version': 5 if version==5 else 4, 'mode': MODE, 'capabilities': (caps if version==5 else [])+replacement_capabilities(result), 'accounts': {s: {'owner': v['owner'], 'root': str(Path(v['root']).resolve()),
                'nickname': nicknames[s]} for s, v in accounts.items()}, 'originals': {s: r['originals'] for s, r in reports.items()},
                'directions': {'A': {**result, 'state': 'ready', 'plan': str(directory),
                                     'plan_sha256': digest(directory / 'plan.json')},
                               'B': {'added': 0, 'skipped': 0, 'state': 'source_only', 'plan': None}}}
    if include_attachments:
        from . import attachments as att
        data=json.loads((output/'B-chat/conversation.json').read_text(encoding='utf-8'))
        manifest['original_assets']={'A':result['assets']['originals'],'B':data['attachment_originals']}
        for slot,item in accounts.items():
            if not att.check_state(Path(item['root']).parent,manifest['original_assets'][slot]):
                raise ValueError('预览期间媒体文件发生变化，请保留任务并重新生成')
    private_json(output / 'sync-plan.json', manifest)
    return {'plan': str(output), **manifest}
