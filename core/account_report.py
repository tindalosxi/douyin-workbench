"""把账号拆解和实际样本保存为可追溯的章节报告。"""
import hashlib
import json
import re
from collections import defaultdict


def breakdown_rows(payload, posts):
    """用口播原文验收逐条拆解，统计只计入可以追溯的分类。"""
    samples = {f'R{i}': post for i, post in enumerate(posts, 1)
               if post.get('transcript_source') and (post.get('transcript') or '').strip()}
    rows = {}
    for item in payload.get('work_breakdowns') or []:
        if not isinstance(item, dict) or not isinstance(item.get('ref'), str):
            continue
        ref = item['ref']
        if ref in rows or ref not in samples:
            continue
        row = {key: item[key].strip()[:500] for key in ('hook', 'structure', 'quote', 'analysis', 'reuse')
               if isinstance(item.get(key), str) and item[key].strip()}
        quote = re.sub(r'\s+', '', row.get('quote', ''))
        transcript = re.sub(r'\s+', '', samples[ref]['transcript'][:3500])
        if len(quote) >= 4 and quote in transcript and row.get('hook') and row.get('structure'):
            if type(item.get("source_report_id")) is int and item["source_report_id"] > 0:
                row["source_report_id"] = item["source_report_id"]
            rows[ref] = row
    return rows, len(samples)


def breakdown_tables(rows, total):
    if not rows:
        return '暂无可核对的开场与脚本分类。已取得口播 %d 条。' % total
    text = f'口播分类覆盖 {len(rows)}/{total} 条。各类别按已分类样本计算占比，每条作品在每个维度只计一次。'
    for field, title in (('hook', '开场类型'), ('structure', '脚本结构')):
        groups = defaultdict(list)
        for ref, row in rows.items():
            groups[row[field]].append(ref)
        lines = [f'### {title}', '', '| 类型 | 条数 | 占比 | 对应作品 |', '| --- | --- | --- | --- |']
        for label, refs in sorted(groups.items(), key=lambda pair: (-len(pair[1]), pair[0])):
            label = label.replace('|', '｜').replace('\n', ' ')
            cited = ' '.join(f'[{ref}]' for ref in refs)
            lines.append(f'| {label} | {len(refs)}/{len(rows)} | {len(refs) / len(rows):.1%} | {cited} |')
        text += '\n\n' + '\n'.join(lines)
    return text


def complete_actions(actions):
    """保留模型正文，缺稿时提供明确标注的本地示范稿。"""
    demos = [
        ("用问题开场", "准备拍一条短视频时，先写下观众正在问的一个问题。比如，有人问怎么让讲解听起来更清楚。你可以先用一句话回答，再给一个具体例子：把一整段流程拆成三个动作，一次只讲一个。录完回放，听听观众能不能复述第一个动作。能复述，就保留这个开头。"),
        ("用前后对照讲方法", "同一件事，怎样讲得更容易跟上？先给大家看一段只有结论的说法，再放一段带操作画面的版本。两段用同一个主题，差别只在有没有具体演示。录制时先拍结果，再补过程。最后请观众指出哪一步还有疑问，下一条就从这个疑问讲起。"),
        ("用清单收束", "如果你正准备拍一条教程，先检查三件事。第一，开头说清看完能做什么。第二，正文给出一个能当场跟做的动作。第三，结尾提醒观众用什么结果判断有没有做对。今天只选其中一项改进，录完自己试一次，看看步骤能不能一遍走通。"),
    ]
    result, seen = [], set()
    for index, (title, demo) in enumerate(demos):
        action = actions[index] if isinstance(actions, list) and index < len(actions) else None
        action = dict(action) if isinstance(action, dict) else {"title": action} if isinstance(action, str) else {}
        script = action.get("script")
        if not isinstance(script, str) or len(script.strip()) < 45 or script.strip() in seen:
            action = {"title": title, "script": demo, "script_source": "本地示范",
                      "steps": "沿示范的表达顺序替换成自己的主题、动作和可核对案例。",
                      "boundary": "通用拍摄示范，需按自己的主题和真实案例调整。"}
        else:
            action["script_source"] = "模型生成"
            action["title"] = action.get("title") or title
        seen.add(action["script"].strip())
        result.append(action)
    return result


def build(payload, posts, notes, account):
    breakdowns, transcript_count = breakdown_rows(payload, posts)
    def value(obj):
        if isinstance(obj, str):
            return obj
        if obj is None:
            return '暂无数据'
        if isinstance(obj, list):
            return '\n\n'.join(value(item) for item in obj) or '暂无数据'
        if isinstance(obj, dict):
            labels = {'audience': '目标人群', 'core_value': '核心价值', 'differentiation': '差异化',
                      'direction': '方向', 'weight': '权重（模型估计）', 'evidence': '依据',
                      'title': '作品或线索', 'type': '类型', 'why': '分析', 'phase': '阶段',
                      'function': '作用', 'technique': '依据与方法', 'steps': '执行步骤',
                      'boundary': '适用条件与限制', 'test': '验证问题', 'method': '对照做法',
                      'metrics': '观察指标', 'stop': '停止或调整条件', 'claim': '观察',
                      'counterexample': '反例或未验证情况'}
            return '\n'.join('**%s：** %s' % (labels.get(k, k), value(v)) for k, v in obj.items() if v is not None)
        return str(obj)

    sections = [
        ('关键结论', value(payload.get('summary')) + '\n\n' + value(payload.get('positioning')) +
         '\n\n**互动观察：** ' + value((payload.get('interaction') or {}).get('note'))),
        ('定位与人群', value(payload.get('positioning'))),
        ('内容结构与表达方法', breakdown_tables(breakdowns, transcript_count) + '\n\n' +
         value({'选题结构': payload.get('topic_structure'),
                                  '开场线索': payload.get('hooks'),
                                  '内容结构': payload.get('content_skeleton')})),
        ('可复用打法', '\n\n'.join(
            '### %d. %s\n\n%s\n\n**完整口播（%s）**\n\n%s' % (
                i, item['title'], value({key: item[key] for key in ('evidence', 'steps', 'boundary') if item.get(key)}),
                item['script_source'], item['script'])
            for i, item in enumerate(payload.get('reusable_actions') or [], 1)
            if isinstance(item, dict) and item.get('script') and item.get('script_source'))
         or value(payload.get('reusable_actions'))),
        ('下一步验证', '以下是建议实验，尚未执行。每次只改变一个变量，记录发布时间和同一观察窗口。\n\n' + (value(payload.get('next_validation')) if payload.get('next_validation') else
         '**开头：** 同一主题分别尝试任务结果前置和问题切入；对比收藏、评论和分享，若有可信播放量再计算比例。\n\n'
         '**正文：** 对比完整操作演示与要点清单，检查评论是否能复述步骤；如果观众仍反复追问关键步骤，补充演示。\n\n'
         '**样本补充：** 优先取得代表作品的完整视频、可信口播转写和评论，再核对画面与标题推断；样本不足时暂停扩大结论。')),
        ('样本与限制', '**作品范围：** 共 %d 条参与统计，最多 100 条提供给分析模型。\n\n'
         '**口播覆盖：** %d 条有来源记录的逐字稿。\n\n**评论覆盖：** %d 条已保存评论，来自 %d 条作品；仅代表采集样本。\n\n%s' % (
             len(posts), sum(bool(p.get('transcript') and p.get('transcript_source')) for p in posts),
             sum(len(p.get('_comment_samples') or []) for p in posts),
             sum(bool(p.get('_comment_samples')) for p in posts),
             '\n'.join('- ' + str(x) for x in (payload.get('warnings') or [])) or '请结合原始样本核对。')),
        ('本次执行记录', value(payload.get('execution')) + '\n\n' +
         ('\n'.join('- ' + str(x) for x in notes) or '使用本地保存的作品样本。')),
    ]
    refs = []
    for i, post in enumerate(posts, 1):
        refs.append({'ref': 'R%d' % i, 'id': post.get('id'), 'title': post.get('title') or '',
                     'url': post.get('url') or '', 'cover': post.get('cover') or '',
                     'content_type': post.get('content_type') or 'video', 'publish_at': post.get('publish_at') or '',
                     'transcript': post.get('transcript') or '',
                     **{key: post.get(key) for key in ('likes', 'comments', 'collects', 'shares', 'duration')},
                     'plays': post.get('plays') or None,
                     'transcript_source': post.get('transcript_source') or '',
                     'comment_samples': post.get('_comment_samples') or [],
                     'breakdown': breakdowns.get('R%d' % i)})
    lines = ['[%(ref)s] %(title)s · 点赞 %(likes)s · 评论 %(comments)s\n%(url)s' %
             {**ref, **{key: '未提供' if ref[key] is None else ref[key] for key in ('likes', 'comments')}}
             for ref in refs]
    sections.insert(5, ('证据与反例', value(payload.get('evidence_and_counterexamples')) if payload.get('evidence_and_counterexamples') else
                     '请对照下方原始作品和评论核验。缺少口播或播放量时，不据此判断完整表达和传播效率。'))
    sections.append(('原始作品与评论证据', '\n\n'.join(lines)))
    comments = ['本次覆盖 %d/%d 条作品，共 %d 条评论。每条作品最多采用 20 条，合并重复文本并排除纯刷屏留言。评论仅代表本次样本。' % (
        sum(bool(ref['comment_samples']) for ref in refs), len(refs),
        sum(len(ref['comment_samples']) for ref in refs))]
    if any(ref['comment_samples'] for ref in refs):
        evidence = [(ref['ref'], ref['comment_samples']) for ref in refs]
        digest = hashlib.sha256(json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        rows = ['| 作品 | 本次采用 | 最近样本入库时间 |', '| --- | --- | --- |']
        for ref, samples in evidence:
            latest = max((str(sample.get('created_at') or '') for sample in samples), default='')
            rows.append(f'| [{ref}] | {len(samples)}/20 | {latest or "未记录"} |')
        comments.extend(['证据快照指纹：' + digest, '\n'.join(rows)])
    for ref in refs:
        if ref['comment_samples']:
            comments.append('[%s] %s\n%s' % (ref['ref'], ref['title'], '\n'.join(
                '- %s（赞 %s，回复 %s，入库时间 %s）' % (c.get('content', ''), c.get('likes', 0), c.get('replies', 0), c.get('created_at') or '未记录') for c in ref['comment_samples'])))
    sections.append(('评论证据范围', '\n\n'.join(comments) if comments else '本次没有已保存的评论样本。'))
    if snapshot := payload.get('profile_snapshot'):
        sections.append(('本次运营资料', '**使用方式：** ' + snapshot['mode'] + '\n\n' +
                         (value(snapshot['context']) if snapshot['context'] else '本次未附运营资料。') +
                         ('\n\n**处理要求：** ' + snapshot['requirements'] if snapshot['requirements'] else '')))
    title = '对标拆解 · ' + ((account or {}).get('nickname') or '账号')
    markdown = '# ' + title + '\n\n' + '\n\n'.join('## %s\n\n%s' % (name, text) for name, text in sections)
    return {'markdown': markdown, 'sections': [{'title': name, 'body': text} for name, text in sections],
            'references': refs, 'sample_count': len(posts), 'breakdown_count': len(breakdowns)}


def saved_document(batch_id, report_id=0):
    from . import db
    report_clause = " AND r.id=?" if report_id else ""
    args = (batch_id, db.active_owner(), report_id) if report_id else (batch_id, db.active_owner())
    row = db.one("SELECT r.payload FROM reports r WHERE r.kind='account_batch' AND r.ref_id=? AND "
                 + db.REPORT_OWNER_SQL + "=?" + report_clause + " ORDER BY r.id DESC LIMIT 1", args)
    return (db.load_report(row)["payload"].get("report_document") or {}) if row else {}


def reusable_breakdowns(batch_id, author_id, posts, profile):
    from . import db

    candidates = db.query(
        "SELECT r.id,r.payload FROM reports r JOIN batches b ON b.id=r.ref_id "
        "WHERE r.kind='account_batch' AND b.owner_account_id=? AND "
        + db.REPORT_OWNER_SQL + "=? AND (b.id=? OR (b.kind='account_breakdown' AND EXISTS ("
        "SELECT 1 FROM posts p WHERE p.batch_id=b.id AND p.account_id=?))) "
        "ORDER BY (b.id=?) DESC,r.id DESC LIMIT 12",
        (db.active_owner(), db.active_owner(), batch_id, author_id, batch_id))
    current = {}
    for index, post in enumerate(posts, 1):
        if post.get("url") and post.get("transcript") and post.get("transcript_source"):
            current[(post["url"], post["transcript"], post["transcript_source"])] = f"R{index}"
    reused = {}
    for row in candidates:
        saved = db.load_report(row)["payload"]
        if saved.get("profile_snapshot") != profile:
            continue
        for ref in (saved.get("report_document") or {}).get("references", []):
            key = (ref.get("url"), ref.get("transcript"), ref.get("transcript_source"))
            target = current.get(key)
            if target and target not in reused and isinstance(ref.get("breakdown"), dict):
                item = {**ref["breakdown"], "ref": target, "source_report_id": row["id"]}
                accepted, _ = breakdown_rows({"work_breakdowns": [item]}, posts)
                if target in accepted:
                    reused[target] = item
        if len(reused) == len(current):
            break
    return list(reused.values())


def work_breakdowns(document):
    return {ref["id"]: {"ref": ref["ref"], **ref["breakdown"]}
            for ref in document.get("references", []) if ref.get("id") and ref.get("breakdown")}
