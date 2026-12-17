"""桌面工具和后台 SMTP 共用的 HTML 邮件模板。"""
from html import escape


def _html_text(value):
    return escape(value).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def render_email(notice, timestamp):
    """网关按 HTML 发送正文，使用表格行和段落保证去掉样式后仍能分行。"""
    title, intro, sections = notice
    parts = [
        '<div style="background:#f1f5f9;padding:18px 8px">',
        '<div style="max-width:600px;margin:0 auto;background:white;border-top:4px solid #14786f;'
        'color:#26394d;font:15px/1.7 Arial,Microsoft YaHei,sans-serif;word-break:break-word;padding:22px">',
        '<div style="color:#14786f;font-weight:bold;letter-spacing:2px">十月文化</div>',
        f'<h2 style="margin:6px 0;font-size:21px">{_html_text(title)}</h2>',
        f'<p style="margin:0 0 18px">{_html_text(intro)}</p>',
    ]
    for label, items in sections:
        parts.append(f'<h3 style="margin:20px 0 8px;color:#11665e;font-size:16px">{escape(label)}</h3>')
        if label == "FTP 登录信息":
            parts.append('<table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f8fa;table-layout:fixed">')
            for item in items:
                key, value = item.split("：", 1)
                parts.append(
                    '<tr><th scope="row" width="88" align="left" style="padding:9px 12px;'
                    f'color:#53677b;font-weight:normal">{escape(key)}</th>'
                    '<td style="padding:9px 12px;font:16px/1.5 Consolas,monospace;'
                    f'white-space:pre-wrap;word-break:break-all">{_html_text(value)}</td></tr>'
                )
            parts.append('</table>')
        else:
            for item in items:
                parts.append(f'<p style="margin:6px 0">{_html_text(item)}</p>')
    parts.append(
        '<p style="border-top:1px solid #dce5ea;margin:22px 0 0;padding-top:12px;'
        f'color:#637588;font-size:13px">发送时间：{escape(timestamp)}</p></div></div>'
    )
    return "".join(parts)
