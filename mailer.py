"""发信模块：QQ 邮箱 SMTP 优先，失败后自动改用 Resend。只用 Python 标准库（3.9+）。

在代码里调用：
    from mailer import send_report
    send_report("今日股票资讯", html="<h1>...</h1>")      # 或 text="纯文本"

命令行调用：
    python mailer.py --test
    python mailer.py --subject "今日股票资讯" --file report.html

环境变量：
    QQ_EMAIL        发件 QQ 邮箱，如 123456@qq.com
    QQ_AUTH_CODE    QQ 邮箱授权码（不是 QQ 密码）
    MAIL_TO         收件人，多个用英文逗号分隔；不填则发给 QQ_EMAIL 自己
    RESEND_API_KEY  可选，备用通道
    RESEND_FROM     可选，默认 onboarding@resend.dev
"""
import argparse
import html as html_lib
import json
import os
import re
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

QQ_HOST = "smtp.qq.com"
RESEND_URL = "https://api.resend.com/emails"
SENDER_NAME = "股票资讯 Agent"
TIMEOUT = 30
RETRIES = 3


class MailError(RuntimeError):
    """所有发信通道都失败。"""


def _env(name, default=""):
    # GitHub Actions 中未配置的 Secret 会变成空字符串，所以用 or 兜底
    return (os.environ.get(name) or "").strip() or default


def _recipients():
    raw = _env("MAIL_TO", _env("QQ_EMAIL"))
    return [a.strip() for a in re.split(r"[,;，；\s]+", raw) if a.strip()]


def _html_to_text(content):
    content = re.sub(r"(?is)<(script|style).*?</\1>", "", content)
    content = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h[1-6])>", "\n", content)
    content = html_lib.unescape(re.sub(r"<[^>]+>", " ", content))
    return re.sub(r"\n\s*\n+", "\n\n", content).strip() or "请使用支持 HTML 的客户端查看。"


def _connect_qq(port):
    context = ssl.create_default_context()
    if port == 465:
        return smtplib.SMTP_SSL(QQ_HOST, port, timeout=TIMEOUT, context=context)
    server = smtplib.SMTP(QQ_HOST, port, timeout=TIMEOUT)
    try:
        server.starttls(context=context)
    except Exception:
        server.close()
        raise
    return server


def _send_qq(subject, html, text, to):
    user = _env("QQ_EMAIL")
    code = _env("QQ_AUTH_CODE").replace(" ", "")

    msg = EmailMessage()
    msg["Subject"] = subject
    # 发件地址必须与登录账号一致，否则 QQ 会拒收
    msg["From"] = formataddr((SENDER_NAME, user))
    msg["To"] = ", ".join(to)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=user.split("@")[-1])
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")

    last_error = None
    for attempt in range(1, RETRIES + 1):
        port = 587 if attempt == 2 else 465  # 第 2 次换端口，应对单个端口不通
        server = None
        try:
            server = _connect_qq(port)
            server.login(user, code)
            refused = server.send_message(msg)
            if refused:
                print(f"[mail] 警告：{len(refused)} 个收件人被拒收：{list(refused.values())}")
            return
        except smtplib.SMTPAuthenticationError:
            raise  # 授权码错误，重试没有意义，还可能触发风控
        except (smtplib.SMTPException, OSError) as exc:
            last_error = exc
            print(f"[mail] QQ SMTP 第 {attempt}/{RETRIES} 次失败（端口 {port}）："
                  f"{type(exc).__name__}: {exc}")
            if attempt < RETRIES:
                time.sleep(5 * attempt)
        finally:
            if server is not None:
                # QQ 有时在投递成功后直接断开连接；quit 报错不代表发送失败
                try:
                    server.quit()
                except (smtplib.SMTPException, OSError):
                    server.close()
    raise last_error


def _send_resend(subject, html, text, to):
    sender = _env("RESEND_FROM", "onboarding@resend.dev")
    payload = {"from": f"Stock Agent <{sender}>", "to": to, "subject": subject, "text": text}
    if html:
        payload["html"] = html
    request = urllib.request.Request(
        RESEND_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {_env('RESEND_API_KEY')}",
            "Content-Type": "application/json",
            "User-Agent": "stock-agent/1.0",  # 默认的 Python-urllib 标识可能被拦
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc


def send_report(subject, html=None, text=None):
    """依次尝试已配置的通道，返回成功的通道名；全部失败则抛出 MailError。"""
    if not (html or text):
        raise ValueError("html 和 text 至少提供一个")
    subject = " ".join(subject.split())  # 标题不允许换行
    text = text or _html_to_text(html)
    to = _recipients()
    if not to:
        raise MailError("没有收件人：请配置 MAIL_TO 或 QQ_EMAIL")

    channels = []
    if _env("QQ_EMAIL") and _env("QQ_AUTH_CODE"):
        channels.append(("QQ SMTP", _send_qq))
    if _env("RESEND_API_KEY"):
        channels.append(("Resend", _send_resend))
    if not channels:
        raise MailError("没有可用通道：请配置 QQ_EMAIL + QQ_AUTH_CODE，或 RESEND_API_KEY，"
                        "并确认 workflow 的 env 里已传入")

    errors = []
    for name, sender in channels:
        try:
            sender(subject, html, text, to)
            print(f"[mail] 发送成功：{name}，收件人 {len(to)} 个")
            return name
        except Exception as exc:
            errors.append(f"{name} -> {type(exc).__name__}: {exc}")
            print(f"[mail] 通道失败：{errors[-1]}")
    raise MailError("所有通道均失败：\n" + "\n".join(errors))


def main():
    parser = argparse.ArgumentParser(description="发送股票资讯邮件")
    parser.add_argument("--test", action="store_true", help="发送一封测试邮件")
    parser.add_argument("--subject", default="今日股票资讯")
    parser.add_argument("--file", help="正文文件；.html/.htm 按 HTML 发送，其余按纯文本")
    args = parser.parse_args()

    if args.test:
        send_report("股票资讯 Agent 测试邮件",
                    html="<h2>发信通道正常</h2><p>这封邮件来自 GitHub Actions。</p>")
    elif args.file:
        with open(args.file, encoding="utf-8") as handle:
            body = handle.read()
        is_html = args.file.lower().endswith((".html", ".htm"))
        send_report(args.subject, **({"html": body} if is_html else {"text": body}))
    else:
        parser.error("请使用 --test 或 --file")


if __name__ == "__main__":
    try:
        main()
    except MailError as error:
        print(f"::error::{str(error).splitlines()[0]}")
        print(error, file=sys.stderr)
        sys.exit(1)
