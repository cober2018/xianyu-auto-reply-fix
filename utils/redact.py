"""凭证打码：API Key、令牌、兑换码、网盘链接不进数据库和日志。"""
import re

from loguru import logger

_KEY = re.compile(r"\b(zsdk_|zsmcp_)[A-Za-z0-9_-]{8,}", re.A)
_C = "[2-9A-HJKMNP-Za-hjkmnp-z]"
# 三段 4 位；不带连字符时要同时有字母和数字，免得误伤长数字和英文单词；网址里的编号不算
_CODE = re.compile(
    rf"(?<![A-Za-z0-9_/-])(?:{_C}{{4}}-{_C}{{4}}-{_C}{{4}}|(?=[a-z]*\d)(?=\d*[a-z]){_C}{{12}})(?![A-Za-z0-9_-])", re.A | re.I)
_URL = re.compile(r"(?:https?://|(?:pan|yun)\.(?:baidu|quark)\.\w+/)[^\s，。；、）)」\"']+", re.I)
_PASSCODE = re.compile(r"((?:提取|访问|兑换)码|密码|pwd)(\s*[:：=为是]?\s*)[A-Za-z0-9]{4,}", re.I)


def hide_credentials(text):
    """聊天和日志用：只打掉 Key、令牌和兑换码。"""
    if not isinstance(text, str):
        return text
    return _CODE.sub("[兑换码已打码]", _KEY.sub(r"\1[已打码]", text))


def hide_all(text):
    """操作记录用：再加上网址和提取码。"""
    if not isinstance(text, str):
        return text
    return _PASSCODE.sub(r"\1\2[已打码]", _URL.sub("[网址已打码]", hide_credentials(text)))


def _patch(record):
    record["message"] = hide_credentials(record["message"])


logger.configure(patcher=_patch)  # 所有日志出口共用
