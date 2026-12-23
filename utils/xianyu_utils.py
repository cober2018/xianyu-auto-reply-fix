import base64
import json
import re
import subprocess
import sys
import threading
import time
import hashlib
import struct
import os
from pathlib import Path
from typing import Any, Dict, List

import blackboxprotobuf
from loguru import logger

import execjs

def get_js_path():
    """获取JavaScript文件的路径"""
    current_dir = os.path.dirname(os.path.abspath(__file__))
    root_dir = os.path.dirname(current_dir)
    js_path = os.path.join(root_dir, 'static', 'xianyu_js_version_2.js')
    return js_path

try:
    # 检查JavaScript运行时是否可用
    available_runtimes = execjs.runtime_names
    logger.info(f"可用的JavaScript运行时: {available_runtimes}")

    # 尝试获取默认运行时
    current_runtime = execjs.get()
    logger.info(f"当前JavaScript运行时: {current_runtime.name}")

    xianyu_js = execjs.compile(open(get_js_path(), 'r', encoding='utf-8').read())
    logger.info("JavaScript文件加载成功")
except Exception as e:
    error_msg = str(e)
    logger.error(f"JavaScript运行时错误: {error_msg}")

    if "Could not find an available JavaScript runtime" in error_msg:
        logger.error("解决方案:")
        logger.error("1. 确保已安装Node.js: apt-get install nodejs")
        logger.error("2. 或安装其他JS运行时: apt-get install nodejs npm")
        logger.error("3. 检查PATH环境变量是否包含Node.js路径")

        # 尝试检测系统中的JavaScript运行时
        import subprocess
        try:
            result = subprocess.run(
                ['node', '--version'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
            )
            if result.returncode == 0:
                logger.info(f"检测到Node.js版本: {result.stdout.strip()}")
            else:
                logger.error("Node.js未正确安装或不在PATH中")
        except FileNotFoundError:
            logger.error("未找到Node.js可执行文件")

    raise RuntimeError(f"无法加载JavaScript文件: {error_msg}")

def trans_cookies(cookies_str: str) -> dict:
    """将cookies字符串转换为字典"""
    if not cookies_str:
        raise ValueError("cookies不能为空")

    cookies_str = str(cookies_str).replace("\ufeff", "").strip()
    cookies = {}
    for cookie in cookies_str.split(";"):
        cookie = cookie.strip()
        if "=" in cookie:
            key, value = cookie.split("=", 1)
            cookies[key.strip()] = value.strip()
    return cookies


def generate_mid() -> str:
    """生成mid"""
    import random
    random_part = int(1000 * random.random())
    timestamp = int(time.time() * 1000)
    return f"{random_part}{timestamp} 0"


def generate_uuid() -> str:
    """生成uuid"""
    timestamp = int(time.time() * 1000)
    return f"-{timestamp}1"


def generate_device_id(user_id: str) -> str:
    """生成设备ID"""
    import random
    
    # 字符集
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    result = []
    
    for i in range(36):
        if i in [8, 13, 18, 23]:
            result.append("-")
        elif i == 14:
            result.append("4")
        else:
            if i == 19:
                # 对于位置19，需要特殊处理
                rand_val = int(16 * random.random())
                result.append(chars[(rand_val & 0x3) | 0x8])
            else:
                rand_val = int(16 * random.random())
                result.append(chars[rand_val])
    
    return ''.join(result) + "-" + user_id


_DEVICE_ID_LOCK = threading.Lock()


def get_stable_device_id(user_id: str, store_path: str = "") -> str:
    """每个用户固定一个 device_id 并持久化到本地文件。

    🔧 防风控关键：device_id 若每次服务重启都随机重建，阿里风控会看到
    「同一个用户反复换新设备」，属于强制重新登录的经典触发条件。
    以 unb（用户ID）为键持久化，Cookie 值变化不影响设备身份。
    """
    user_id = str(user_id)
    path = Path(store_path or os.getenv("XIANYU_DEVICE_ID_STORE", "data/device_ids.json"))
    with _DEVICE_ID_LOCK:
        try:
            mapping = {}
            if path.is_file():
                mapping = json.loads(path.read_text(encoding="utf-8"))
            device_id = mapping.get(user_id)
            if not device_id:
                device_id = generate_device_id(user_id)
                mapping[user_id] = device_id
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(path)
                logger.info(f"为用户 {user_id[:6]}*** 生成并持久化稳定 device_id")
            return device_id
        except Exception as e:
            logger.warning(f"读取 device_id 持久化存储失败，回退随机生成: {e}")
            return generate_device_id(user_id)


def generate_sign(t: str, token: str, data: str) -> str:
    """生成签名"""
    app_key = "34839810"
    msg = f"{token}&{t}&{app_key}&{data}"

    # 使用MD5生成签名
    md5_hash = hashlib.md5()
    md5_hash.update(msg.encode('utf-8'))
    return md5_hash.hexdigest()


def get_runtime_platform_fingerprint() -> Dict[str, str]:
    """真实运行平台的指纹要素。

    UA 声称的系统与 navigator.platform 不一致是典型指纹矛盾点，比单字段造假更容易被风控识别；
    浏览器画像只允许在真实平台内随机化，不允许跨平台伪装。
    """
    if os.name == 'nt':
        return {
            'ua_platform': 'Windows NT 10.0; Win64; x64',
            'navigator_platform': 'Win32',
            'sec_ch_ua_platform': '"Windows"',
            'profile_prefix': 'win',
            'ua_ch_platform_version': '19.0.0',
            'ua_ch_architecture': 'x86',
            'ua_ch_bitness': '64',
        }
    if sys.platform == 'darwin':
        # Chrome UA reduction 将 macOS 版本统一冻结在 10_15_7，与本机大版本无关
        try:
            machine = (os.uname().machine or '').lower()
        except Exception:
            machine = 'x86_64'
        return {
            'ua_platform': 'Macintosh; Intel Mac OS X 10_15_7',
            'navigator_platform': 'MacIntel',
            'sec_ch_ua_platform': '"macOS"',
            'profile_prefix': 'mac',
            'ua_ch_platform_version': '10.15.7',
            # Apple Silicon 上真实 Chrome 报 arm + MacIntel(兼容保留),x86 机型报 x86
            'ua_ch_architecture': 'arm' if 'arm' in machine else 'x86',
            'ua_ch_bitness': '64',
        }
    return {
        'ua_platform': 'X11; Linux x86_64',
        'navigator_platform': 'Linux x86_64',
        'sec_ch_ua_platform': '"Linux"',
        'profile_prefix': 'linux',
        'ua_ch_platform_version': '6.8.0',
        'ua_ch_architecture': 'x86',
        'ua_ch_bitness': '64',
    }


def build_runtime_chrome_ua(version: str = '138.0.0.0', family: str = 'chrome') -> str:
    """按真实运行平台生成 Chrome UA；family 传 'edge' 时带 Edg 后缀。"""
    suffix = f' Edg/{version}' if family == 'edge' else ''
    return (
        f"Mozilla/5.0 ({get_runtime_platform_fingerprint()['ua_platform']}) "
        f"AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{version} Safari/537.36{suffix}"
    )


_LOCAL_BROWSER_CACHE: Dict[str, Any] = {}


def _detect_local_chrome() -> Dict[str, Any]:
    """探测本机真实 Chrome/Edge 版本(带缓存),失败返回空版本走兼容默认值。"""
    if 'result' in _LOCAL_BROWSER_CACHE:
        return _LOCAL_BROWSER_CACHE['result']

    if sys.platform == 'darwin':
        candidates = [
            ('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', 'chrome'),
            ('/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge', 'edge'),
            ('/Applications/Chromium.app/Contents/MacOS/Chromium', 'chrome'),
        ]
    elif os.name == 'nt':
        candidates = []
        for env_dir in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
            base = os.getenv(env_dir, '')
            if base:
                candidates.append((os.path.join(base, 'Google', 'Chrome', 'Application', 'chrome.exe'), 'chrome'))
                candidates.append((os.path.join(base, 'Microsoft', 'Edge', 'Application', 'msedge.exe'), 'edge'))
    else:
        candidates = [
            ('/usr/bin/google-chrome', 'chrome'),
            ('/usr/bin/google-chrome-stable', 'chrome'),
            ('/usr/bin/microsoft-edge', 'edge'),
            ('/usr/bin/chromium-browser', 'chrome'),
            ('/usr/bin/chromium', 'chrome'),
        ]

    result = {'version': '', 'family': 'chrome'}
    for browser_path, family in candidates:
        if not browser_path or not os.path.exists(browser_path):
            continue
        try:
            output = subprocess.check_output(
                [browser_path, '--version'],
                timeout=8, encoding='utf-8', errors='ignore',
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            match = re.search(r'(\d+\.\d+\.\d+\.\d+)', output or '')
            if match:
                result = {'version': match.group(1), 'family': family}
                break
        except Exception:
            continue

    _LOCAL_BROWSER_CACHE['result'] = result
    return result


def resolve_headless_flag(show_browser: bool) -> bool:
    """有头登录开关的安全解析：请求有头但环境无显示器时自动回退无头。

    show_browser 默认开启(防风控，真窗口指纹远好于无头)；macOS/Windows 始终可开窗，
    Linux 仅在 DISPLAY 存在(如 xvfb)时开窗，否则回退无头避免启动失败。
    """
    if not show_browser:
        return True
    if os.name == 'nt' or sys.platform == 'darwin':
        return False
    return not bool(os.environ.get('DISPLAY'))


def _chrome_brand_list(brand_name: str, major: str) -> str:
    """按 Chromium 的规则生成 sec-ch-ua：占位品牌的写法和三项顺序都随主版本号变化。"""
    seed = int(major)
    chars = [' ', '(', ':', '-', '.', '/', ')', ';', '=', '?', '_']
    grease = (f'Not{chars[seed % 11]}A{chars[(seed + 1) % 11]}Brand', ['8', '99', '24'][seed % 3])
    order = [(0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)][seed % 6]
    brands = [None, None, None]
    for position, brand in zip(order, (grease, ('Chromium', major), (brand_name, major))):
        brands[position] = brand
    return ', '.join(f'"{name}";v="{version}"' for name, version in brands)


def get_consistent_browser_identity() -> Dict[str, str]:
    """所有 HTTP 侧 UA / sec-ch-ua / sec-ch-ua-platform 的统一出口。

    平台跟随真实运行系统、版本跟随本机真实 Chrome,保证与随后处理登录/验证的
    浏览器指纹完全一致;同一账号的所有出站请求呈现同一个浏览器身份。
    """
    info = _detect_local_chrome()
    version = info['version'] or '138.0.0.0'
    family = info['family']
    major_version = version.split('.', 1)[0]
    brand_name = 'Microsoft Edge' if family == 'edge' else 'Google Chrome'
    return {
        # 真实 Chrome 的 UA 只报主版本号，后三段固定为 0
        'user_agent': build_runtime_chrome_ua(f'{major_version}.0.0.0', family),
        'sec_ch_ua': _chrome_brand_list(brand_name, major_version),
        'sec_ch_ua_platform': get_runtime_platform_fingerprint()['sec_ch_ua_platform'],
    }


class MessagePackDecoder:
    """MessagePack解码器的纯Python实现"""
    
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.length = len(data)
    
    def read_byte(self) -> int:
        if self.pos >= self.length:
            raise ValueError("Unexpected end of data")
        byte = self.data[self.pos]
        self.pos += 1
        return byte
    
    def read_bytes(self, count: int) -> bytes:
        if self.pos + count > self.length:
            raise ValueError("Unexpected end of data")
        result = self.data[self.pos:self.pos + count]
        self.pos += count
        return result
    
    def read_uint8(self) -> int:
        return self.read_byte()
    
    def read_uint16(self) -> int:
        return struct.unpack('>H', self.read_bytes(2))[0]
    
    def read_uint32(self) -> int:
        return struct.unpack('>I', self.read_bytes(4))[0]
    
    def read_uint64(self) -> int:
        return struct.unpack('>Q', self.read_bytes(8))[0]
    
    def read_int8(self) -> int:
        return struct.unpack('>b', self.read_bytes(1))[0]
    
    def read_int16(self) -> int:
        return struct.unpack('>h', self.read_bytes(2))[0]
    
    def read_int32(self) -> int:
        return struct.unpack('>i', self.read_bytes(4))[0]
    
    def read_int64(self) -> int:
        return struct.unpack('>q', self.read_bytes(8))[0]
    
    def read_float32(self) -> float:
        return struct.unpack('>f', self.read_bytes(4))[0]
    
    def read_float64(self) -> float:
        return struct.unpack('>d', self.read_bytes(8))[0]
    
    def read_string(self, length: int) -> str:
        return self.read_bytes(length).decode('utf-8')
    
    def decode_value(self) -> Any:
        """解码单个MessagePack值"""
        if self.pos >= self.length:
            raise ValueError("Unexpected end of data")
            
        format_byte = self.read_byte()
        
        # Positive fixint (0xxxxxxx)
        if format_byte <= 0x7f:
            return format_byte
        
        # Fixmap (1000xxxx)
        elif 0x80 <= format_byte <= 0x8f:
            size = format_byte & 0x0f
            return self.decode_map(size)
        
        # Fixarray (1001xxxx)
        elif 0x90 <= format_byte <= 0x9f:
            size = format_byte & 0x0f
            return self.decode_array(size)
        
        # Fixstr (101xxxxx)
        elif 0xa0 <= format_byte <= 0xbf:
            size = format_byte & 0x1f
            return self.read_string(size)
        
        # nil
        elif format_byte == 0xc0:
            return None
        
        # false
        elif format_byte == 0xc2:
            return False
        
        # true
        elif format_byte == 0xc3:
            return True
        
        # bin 8
        elif format_byte == 0xc4:
            size = self.read_uint8()
            return self.read_bytes(size)
        
        # bin 16
        elif format_byte == 0xc5:
            size = self.read_uint16()
            return self.read_bytes(size)
        
        # bin 32
        elif format_byte == 0xc6:
            size = self.read_uint32()
            return self.read_bytes(size)
        
        # float 32
        elif format_byte == 0xca:
            return self.read_float32()
        
        # float 64
        elif format_byte == 0xcb:
            return self.read_float64()
        
        # uint 8
        elif format_byte == 0xcc:
            return self.read_uint8()
        
        # uint 16
        elif format_byte == 0xcd:
            return self.read_uint16()
        
        # uint 32
        elif format_byte == 0xce:
            return self.read_uint32()
        
        # uint 64
        elif format_byte == 0xcf:
            return self.read_uint64()
        
        # int 8
        elif format_byte == 0xd0:
            return self.read_int8()
        
        # int 16
        elif format_byte == 0xd1:
            return self.read_int16()
        
        # int 32
        elif format_byte == 0xd2:
            return self.read_int32()
        
        # int 64
        elif format_byte == 0xd3:
            return self.read_int64()
        
        # str 8
        elif format_byte == 0xd9:
            size = self.read_uint8()
            return self.read_string(size)
        
        # str 16
        elif format_byte == 0xda:
            size = self.read_uint16()
            return self.read_string(size)
        
        # str 32
        elif format_byte == 0xdb:
            size = self.read_uint32()
            return self.read_string(size)
        
        # array 16
        elif format_byte == 0xdc:
            size = self.read_uint16()
            return self.decode_array(size)
        
        # array 32
        elif format_byte == 0xdd:
            size = self.read_uint32()
            return self.decode_array(size)
        
        # map 16
        elif format_byte == 0xde:
            size = self.read_uint16()
            return self.decode_map(size)
        
        # map 32
        elif format_byte == 0xdf:
            size = self.read_uint32()
            return self.decode_map(size)
        
        # Negative fixint (111xxxxx)
        elif format_byte >= 0xe0:
            return format_byte - 0x100
        
        raise ValueError(f"Unknown format byte: {format_byte:02x}")

    def decode_array(self, size: int) -> List[Any]:
        """解码数组"""
        return [self.decode_value() for _ in range(size)]

    def decode_map(self, size: int) -> Dict[Any, Any]:
        """解码字典"""
        result = {}
        for _ in range(size):
            key = self.decode_value()
            value = self.decode_value()
            result[key] = value
        return result

    def decode(self) -> Any:
        """解码整个MessagePack数据"""
        return self.decode_value()


def decrypt(data: str) -> str:
    """解密消息数据"""
    import json as json_module  # 使用别名避免作用域冲突

    try:
        # 确保输入数据是字符串类型
        if not isinstance(data, str):
            data = str(data)

        # 清理数据，移除可能的非ASCII字符
        try:
            # 尝试编码为ASCII，如果失败则使用UTF-8编码后再解码
            data.encode('ascii')
        except UnicodeEncodeError:
            # 如果包含非ASCII字符，先编码为UTF-8字节，再解码为ASCII兼容的字符串
            data = data.encode('utf-8', errors='ignore').decode('ascii', errors='ignore')

        # Base64解码
        try:
            decoded_data = base64.b64decode(data)
        except Exception as decode_error:
            # 如果base64解码失败，尝试添加填充
            missing_padding = len(data) % 4
            if missing_padding:
                data += '=' * (4 - missing_padding)
            decoded_data = base64.b64decode(data)

        # 使用MessagePack解码器解码数据
        decoder = MessagePackDecoder(decoded_data)
        decoded_value = decoder.decode()

        # 如果解码后的值是字典，转换为JSON字符串
        if isinstance(decoded_value, dict):
            def json_serializer(obj):
                if isinstance(obj, bytes):
                    return obj.decode('utf-8', errors='ignore')
                raise TypeError(f"Type {type(obj)} not serializable")

            return json_module.dumps(decoded_value, default=json_serializer, ensure_ascii=False)

        # 如果是其他类型，尝试转换为字符串
        return str(decoded_value)

    except Exception as e:
        raise Exception(f"解密失败: {str(e)}")

if __name__ == '__main__':
    msg = "ggGLAYEBsjMxNDk2MzcwNjNAZ29vZmlzaAKzNDc5ODMzODkwOTZAZ29vZmlzaAOxMzQxNjU2NTI3NDU0Mi5QTk0EAAXPAAABlbKji20GggFlA4UBoAK6W+aIkeW3suaLjeS4i++8jOW+heS7mOasvl0DoAQaBdoEKnsiY29udGVudFR5cGUiOjI2LCJkeENhcmQiOnsiaXRlbSI6eyJtYWluIjp7ImNsaWNrUGFyYW0iOnsiYXJnMSI6Ik1zZ0NhcmQiLCJhcmdzIjp7InNvdXJjZSI6ImltIiwidGFza19pZCI6IjNleFFKSE9UbVBVMSIsIm1zZ19pZCI6ImNjOGJjMmRmN2M5MzRkZjA4NmUwNTY3Y2I2OWYxNTczIn19LCJleENvbnRlbnQiOnsiYmdDb2xvciI6IiNGRkZGRkYiLCJidXR0b24iOnsiYmdDb2xvciI6IiNGRkU2MEYiLCJib3JkZXJDb2xvciI6IiNGRkU2MEYiLCJjbGlja1BhcmFtIjp7ImFyZzEiOiJNc2dDYXJkQWN0aW9uIiwiYXJncyI6eyJzb3VyY2UiOiJpbSIsInRhc2tfaWQiOiIzZXhRSkhPVG1QVTEiLCJtc2dfaWQiOiJjYzhiYzJkZjdjOTM0ZGYwODZlMDU2N2NiNjlmMTU3MyJ9fSwiZm9udENvbG9yIjoiIzMzMzMzMyIsInRhcmdldFVybCI6ImZsZWFtYXJrZXQ6Ly9hZGp1c3RfcHJpY2U/Zmx1dHRlcj10cnVlJmJpek9yZGVySWQ9MjUwMzY4ODEyNjM1NjYzNjM3MCIsInRleHQiOiLkv67mlLnku7fmoLwifSwiZGVzYyI6Iuivt+WPjOaWueayn+mAmuWPiuaXtuehruiupOS7t+agvCIsImRlc2NDb2xvciI6IiNBM0EzQTMiLCJ0aXRsZSI6IuaIkeW3suaLjeS4i++8jOW+heS7mOasviIsInVwZ3JhZGUiOnsidGFyZ2V0VXJsIjoiaHR0cHM6Ly9oNS5tLmdvb2Zpc2guY29tL2FwcC9pZGxlRmlzaC1GMmUvZm0tZG93bmxhb2QvaG9tZS5odG1sP25vUmVkcmllY3Q9dHJ1ZSZjYW5CYWNrPXRydWUmY2hlY2tWZXJzaW9uPXRydWUiLCJ2ZXJzaW9uIjoiNy43LjkwIn19LCJ0YXJnZXRVcmwiOiJmbGVhbWFya2V0Oi8vb3JkZXJfZGV0YWlsP2lkPTI1MDM2ODgxMjYzNTY2MzYzNzAmcm9sZT1zZWxsZXIifX0sInRlbXBsYXRlIjp7Im5hbWUiOiJpZGxlZmlzaF9tZXNzYWdlX3RyYWRlX2NoYXRfY2FyZCIsInVybCI6Imh0dHBzOi8vZGluYW1pY3guYWxpYmFiYXVzZXJjb250ZW50LmNvbS9wdWIvaWRsZWZpc2hfbWVzc2FnZV90cmFkZV9jaGF0X2NhcmQvMTY2NzIyMjA1Mjc2Ny9pZGxlZmlzaF9tZXNzYWdlX3RyYWRlX2NoYXRfY2FyZC56aXAiLCJ2ZXJzaW9uIjoiMTY2NzIyMjA1Mjc2NyJ9fX0HAQgBCQAK3gAQpmJpelRhZ9oAe3sic291cmNlSWQiOiJDMkM6M2V4UUpIT1RtUFUxIiwidGFza05hbWUiOiLlt7Lmi43kuItf5pyq5LuY5qy+X+WNluWutiIsIm1hdGVyaWFsSWQiOiIzZXhRSkhPVG1QVTEiLCJ0YXNrSWQiOiIzZXhRSkhPVG1QVTEifbFjbG9zZVB1c2hSZWNlaXZlcqVmYWxzZbFjbG9zZVVucmVhZE51bWJlcqVmYWxzZaxkZXRhaWxOb3RpY2W6W+aIkeW3suaLjeS4i++8jOW+heS7mOasvl2nZXh0SnNvbtoBr3sibXNnQXJncyI6eyJ0YXNrX2lkIjoiM2V4UUpIT1RtUFUxIiwic291cmNlIjoiaW0iLCJtc2dfaWQiOiJjYzhiYzJkZjdjOTM0ZGYwODZlMDU2N2NiNjlmMTU3MyJ9LCJxdWlja1JlcGx5IjoiMSIsIm1zZ0FyZzEiOiJNc2dDYXJkIiwidXBkYXRlS2V5IjoiNDc5ODMzODkwOTY6MjUwMzY4ODEyNjM1NjYzNjM3MDoxX25vdF9wYXlfc2VsbGVyIiwibWVzc2FnZUlkIjoiY2M4YmMyZGY3YzkzNGRmMDg2ZTA1NjdjYjY5ZjE1NzMiLCJtdWx0aUNoYW5uZWwiOnsiaHVhd2VpIjoiRVhQUkVTUyIsInhpYW9taSI6IjEwODAwMCIsIm9wcG8iOiJFWFBSRVNTIiwiaG9ub3IiOiJOT1JNQUwiLCJhZ29vIjoicHJvZHVjdCIsInZpdm8iOiJPUkRFUiJ9LCJjb250ZW50VHlwZSI6IjI2IiwiY29ycmVsYXRpb25Hcm91cElkIjoiM2V4UUpIT1RtUFUxX0ZGcjRHT1NuOE9RbyJ9qHJlY2VpdmVyrTIyMDI2NDA5MTgwNzmrcmVkUmVtaW5kZXKy562J5b6F5Lmw5a625LuY5qy+sHJlZFJlbWluZGVyU3R5bGWhMa9yZW1pbmRlckNvbnRlbnS6W+aIkeW3suaLjeS4i++8jOW+heS7mOasvl2ucmVtaW5kZXJOb3RpY2W75Lmw5a625bey5ouN5LiL77yM5b6F5LuY5qy+rXJlbWluZGVyVGl0bGW75Lmw5a625bey5ouN5LiL77yM5b6F5LuY5qy+q3JlbWluZGVyVXJs2gCaZmxlYW1hcmtldDovL21lc3NhZ2VfY2hhdD9pdGVtSWQ9OTAwMDUyNjQ0Mjc3JnBlZXJVc2VySWQ9MzE0OTYzNzA2MyZwZWVyVXNlck5pY2s955S3KioqeSZzaWQ9NDc5ODMzODkwOTYmbWVzc2FnZUlkPWNjOGJjMmRmN2M5MzRkZjA4NmUwNTY3Y2I2OWYxNTczJmFkdj1ub6xzZW5kZXJVc2VySWSqMzE0OTYzNzA2M65zZW5kZXJVc2VyVHlwZaEwq3Nlc3Npb25UeXBloTGqdXBkYXRlSGVhZKR0cnVlDAEDgahuZWVkUHVzaKR0cnVl"
    msg = "ggGLAYEBsjMxNDk2MzcwNjNAZ29vZmlzaAKzNDc5ODMzODkwOTZAZ29vZmlzaAOxMzQxNjU2NTI3NDU0Mi5QTk0EAAXPAAABlbKji20GggFlA4UBoAK6W+aIkeW3suaLjeS4i++8jOW+heS7mOasvl0DoAQaBdoEKnsiY29udGVudFR5cGUiOjI2LCJkeENhcmQiOnsiaXRlbSI6eyJtYWluIjp7ImNsaWNrUGFyYW0iOnsiYXJnMSI6Ik1zZ0NhcmQiLCJhcmdzIjp7InNvdXJjZSI6ImltIiwidGFza19pZCI6IjNleFFKSE9UbVBVMSIsIm1zZ19pZCI6ImNjOGJjMmRmN2M5MzRkZjA4NmUwNTY3Y2I2OWYxNTczIn19LCJleENvbnRlbnQiOnsiYmdDb2xvciI6IiNGRkZGRkYiLCJidXR0b24iOnsiYmdDb2xvciI6IiNGRkU2MEYiLCJib3JkZXJDb2xvciI6IiNGRkU2MEYiLCJjbGlja1BhcmFtIjp7ImFyZzEiOiJNc2dDYXJkQWN0aW9uIiwiYXJncyI6eyJzb3VyY2UiOiJpbSIsInRhc2tfaWQiOiIzZXhRSkhPVG1QVTEiLCJtc2dfaWQiOiJjYzhiYzJkZjdjOTM0ZGYwODZlMDU2N2NiNjlmMTU3MyJ9fSwiZm9udENvbG9yIjoiIzMzMzMzMyIsInRhcmdldFVybCI6ImZsZWFtYXJrZXQ6Ly9hZGp1c3RfcHJpY2U/Zmx1dHRlcj10cnVlJmJpek9yZGVySWQ9MjUwMzY4ODEyNjM1NjYzNjM3MCIsInRleHQiOiLkv67mlLnku7fmoLwifSwiZGVzYyI6Iuivt+WPjOaWueayn+mAmuWPiuaXtuehruiupOS7t+agvCIsImRlc2NDb2xvciI6IiNBM0EzQTMiLCJ0aXRsZSI6IuaIkeW3suaLjeS4i++8jOW+heS7mOasviIsInVwZ3JhZGUiOnsidGFyZ2V0VXJsIjoiaHR0cHM6Ly9oNS5tLmdvb2Zpc2guY29tL2FwcC9pZGxlRmlzaC1GMmUvZm0tZG93bmxhb2QvaG9tZS5odG1sP25vUmVkcmllY3Q9dHJ1ZSZjYW5CYWNrPXRydWUmY2hlY2tWZXJzaW9uPXRydWUiLCJ2ZXJzaW9uIjoiNy43LjkwIn19LCJ0YXJnZXRVcmwiOiJmbGVhbWFya2V0Oi8vb3JkZXJfZGV0YWlsP2lkPTI1MDM2ODgxMjYzNTY2MzYzNzAmcm9sZT1zZWxsZXIifX0sInRlbXBsYXRlIjp7Im5hbWUiOiJpZGxlZmlzaF9tZXNzYWdlX3RyYWRlX2NoYXRfY2FyZCIsInVybCI6Imh0dHBzOi8vZGluYW1pY3guYWxpYmFiYXVzZXJjb250ZW50LmNvbS9wdWIvaWRsZWZpc2hfbWVzc2FnZV90cmFkZV9jaGF0X2NhcmQvMTY2NzIyMjA1Mjc2Ny9pZGxlZmlzaF9tZXNzYWdlX3RyYWRlX2NoYXRfY2FyZC56aXAiLCJ2ZXJzaW9uIjoiMTY2NzIyMjA1Mjc2NyJ9fX0HAQgBCQAK3gAQpmJpelRhZ9oAe3sic291cmNlSWQiOiJDMkM6M2V4UUpIT1RtUFUxIiwidGFza05hbWUiOiLlt7Lmi43kuItf5pyq5LuY5qy+X+WNluWutiIsIm1hdGVyaWFsSWQiOiIzZXhRSkhPVG1QVTEiLCJ0YXNrSWQiOiIzZXhRSkhPVG1QVTEifbFjbG9zZVB1c2hSZWNlaXZlcqVmYWxzZbFjbG9zZVVucmVhZE51bWJlcqVmYWxzZaxkZXRhaWxOb3RpY2W6W+aIkeW3suaLjeS4i++8jOW+heS7mOasvl2nZXh0SnNvbtoBr3sibXNnQXJncyI6eyJ0YXNrX2lkIjoiM2V4UUpIT1RtUFUxIiwic291cmNlIjoiaW0iLCJtc2dfaWQiOiJjYzhiYzJkZjdjOTM0ZGYwODZlMDU2N2NiNjlmMTU3MyJ9LCJxdWlja1JlcGx5IjoiMSIsIm1zZ0FyZzEiOiJNc2dDYXJkIiwidXBkYXRlS2V5IjoiNDc5ODMzODkwOTY6MjUwMzY4ODEyNjM1NjYzNjM3MDoxX25vdF9wYXlfc2VsbGVyIiwibWVzc2FnZUlkIjoiY2M4YmMyZGY3YzkzNGRmMDg2ZTA1NjdjYjY5ZjE1NzMiLCJtdWx0aUNoYW5uZWwiOnsiaHVhd2VpIjoiRVhQUkVTUyIsInhpYW9taSI6IjEwODAwMCIsIm9wcG8iOiJFWFBSRVNTIiwiaG9ub3IiOiJOT1JNQUwiLCJhZ29vIjoicHJvZHVjdCIsInZpdm8iOiJPUkRFUiJ9LCJjb250ZW50VHlwZSI6IjI2IiwiY29ycmVsYXRpb25Hcm91cElkIjoiM2V4UUpIT1RtUFUxX0ZGcjRHT1NuOE9RbyJ9qHJlY2VpdmVyrTIyMDI2NDA5MTgwNzmrcmVkUmVtaW5kZXKy562J5b6F5Lmw5a625LuY5qy+sHJlZFJlbWluZGVyU3R5bGWhMa9yZW1pbmRlckNvbnRlbnS6W+aIkeW3suaLjeS4i++8jOW+heS7mOasvl2ucmVtaW5kZXJOb3RpY2W75Lmw5a625bey5ouN5LiL77yM5b6F5LuY5qy+rXJlbWluZGVyVGl0bGW75Lmw5a625bey5ouN5LiL77yM5b6F5LuY5qy+q3JlbWluZGVyVXJs2gCaZmxlYW1hcmtldDovL21lc3NhZ2VfY2hhdD9pdGVtSWQ9OTAwMDUyNjQ0Mjc3JnBlZXJVc2VySWQ9MzE0OTYzNzA2MyZwZWVyVXNlck5pY2s955S3KioqeSZzaWQ9NDc5ODMzODkwOTYmbWVzc2FnZUlkPWNjOGJjMmRmN2M5MzRkZjA4NmUwNTY3Y2I2OWYxNTczJmFkdj1ub6xzZW5kZXJVc2VySWSqMzE0OTYzNzA2M65zZW5kZXJVc2VyVHlwZaEwq3Nlc3Npb25UeXBloTGqdXBkYXRlSGVhZKR0cnVlDAEDgahuZWVkUHVzaKR0cnVl"

    res = decrypt(msg)
    print(res)
