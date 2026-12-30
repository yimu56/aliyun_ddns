#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
阿里云 DDNS 客户端
- 通过阿里云云解析 DNS API（RPC 风格，HMAC-SHA1 签名）更新指定域名的 A 记录
- 只有公网 IP 发生变化时才调用 API，避免浪费调用量
- 支持云湖机器人通知
- 日志默认写入 /var/log/ddns.log（路径由 DDNS_LOG 控制），自动按大小轮转

依赖：Python 3.8+ 标准库（无需第三方包）
"""

import base64
import configparser
import hashlib
import hmac
import json
import logging
import logging.handlers
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

CONFIG_PATH = os.environ.get("DDNS_CONFIG", "/etc/ddns/config.ini")
LOG_PATH = os.environ.get("DDNS_LOG", "/var/log/ddns.log")
STATE_PATH = os.environ.get("DDNS_STATE", "/var/lib/ddns/last_ip")

# 获取公网 IP 的回显服务，取多数结果
IP_PROVIDERS = [
    "https://ipv4.icanhazip.com",
    "https://ifconfig.me/ip",
    "https://api.ipify.org",
    "https://ip.3322.net",
]


def setup_logger():
    logger = logging.getLogger("ddns")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
    try:
        fh = logging.handlers.RotatingFileHandler(
            LOG_PATH, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except PermissionError:
        # 无写权限时退到标准输出，便于调试
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    return logger


def percent_encode(s):
    """阿里云 RPC 签名要求的 RFC3986 编码，~ 不编码，空格编码为 %20"""
    return quote(str(s), safe="~")


def sign_v3(access_key_secret, params, method="POST"):
    """
    阿里云 RPC 风格签名（HMAC-SHA1）。
    params 需包含公共参数与业务参数。
    返回待追加到请求中的 Signature 值。
    """
    sorted_params = sorted(params.items())
    canonical = "&".join(
        f"{percent_encode(k)}={percent_encode(v)}" for k, v in sorted_params
    )
    string_to_sign = f"{method}&{percent_encode('/')}&{percent_encode(canonical)}"
    key = (access_key_secret + "&").encode("utf-8")
    digest = hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("utf-8")


class AliyunDNS:
    ENDPOINT = "https://alidns.aliyuncs.com/"

    def __init__(self, ak_id, ak_secret, logger):
        self.ak_id = ak_id
        self.ak_secret = ak_secret
        self.log = logger

    def _call(self, action, extra_params=None, timeout=15):
        params = {
            "AccessKeyId": self.ak_id,
            "Action": action,
            "Format": "JSON",
            "SignatureMethod": "HMAC-SHA1",
            "SignatureNonce": str(uuid.uuid4()),
            "SignatureVersion": "1.0",
            "Timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "Version": "2015-01-09",
        }
        if extra_params:
            params.update(extra_params)

        signature = sign_v3(self.ak_secret, params)
        params["Signature"] = signature

        # 请求体用表单编码即可；Timestamp 中的冒号等由 urlencode 处理为 %3A，服务端可正常解析
        body = urlencode(params).encode("utf-8")
        req = Request(self.ENDPOINT, data=body, method="POST", headers={
            "Content-Type": "application/x-www-form-urlencoded",
        })

        try:
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            self.log.error("API %s 失败 HTTP %s: %s", action, e.code, raw)
            raise
        except URLError as e:
            self.log.error("API %s 网络错误: %s", action, e.reason)
            raise

    def list_records(self, domain, rr, rtype="A"):
        """返回 (total, records[])"""
        data = self._call("DescribeDomainRecords", {
            "DomainName": domain,
            "RRKeyWord": rr,
            "TypeKeyWord": rtype,
            "PageSize": "100",
        })
        records = data.get("DomainRecords", {}).get("Record", [])
        # 精确匹配 RR 名
        records = [r for r in records if r.get("RR") == rr and r.get("Type") == rtype]
        return int(data.get("TotalCount", 0)), records

    def add_record(self, domain, rr, value, ttl, rtype="A"):
        data = self._call("AddDomainRecord", {
            "DomainName": domain,
            "RR": rr,
            "Type": rtype,
            "Value": value,
            "TTL": str(ttl),
        })
        self.log.info("新增记录成功 RecordId=%s", data.get("RecordId"))
        return data.get("RecordId")

    def update_record(self, record_id, rr, value, ttl, rtype="A"):
        self._call("UpdateDomainRecord", {
            "RecordId": record_id,
            "RR": rr,
            "Type": rtype,
            "Value": value,
            "TTL": str(ttl),
        })
        self.log.info("更新记录成功 RecordId=%s -> %s", record_id, value)


def get_public_ip(logger, retries=3):
    """多源获取公网 IPv4，取出现次数最多的结果"""
    votes = {}
    for attempt in range(retries):
        for url in IP_PROVIDERS:
            try:
                req = Request(url, headers={"User-Agent": "curl/8.0"})
                with urlopen(req, timeout=8) as resp:
                    ip = resp.read().decode("utf-8", "replace").strip()
                if ip and ip.count(".") == 3 and all(
                        0 <= int(p) <= 255 for p in ip.split(".") if p.isdigit()):
                    votes[ip] = votes.get(ip, 0) + 1
            except Exception as e:
                logger.debug("源 %s 失败: %s", url, e)
        if votes:
            best = max(votes.items(), key=lambda x: x[1])
            if best[1] >= 2 or len(votes) == 1:
                return best[0]
        time.sleep(2)
    if votes:
        return max(votes.items(), key=lambda x: x[1])[0]
    return None


def yunhu_notify(webhook, recv_id, recv_type, text, logger):
    """推送云湖机器人消息，失败不影响主流程"""
    if not webhook:
        return
    payload = {
        "recvId": recv_id,
        "recvType": recv_type,
        "contentType": "text",
        "content": {"text": text},
    }
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(webhook, data=data, method="POST",
                      headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=10) as resp:
            logger.debug("云湖通知返回: %s", resp.read().decode("utf-8", "replace"))
    except Exception as e:
        logger.warning("云湖通知失败: %s", e)


def read_last_ip():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return f.read().strip()
    except (FileNotFoundError, PermissionError):
        return None


def write_last_ip(ip):
    try:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            f.write(ip + "\n")
    except Exception:
        pass


def load_config():
    """优先读配置文件；文件不可读时回退到环境变量。"""
    cfg = configparser.ConfigParser()
    if cfg.read(CONFIG_PATH, encoding="utf-8"):
        return cfg

    # 环境变量回退（容器场景）
    env = os.environ
    if env.get("ALIYUN_AK_ID") and env.get("ALIYUN_AK_SECRET"):
        cfg["aliyun"] = {
            "access_key_id": env["ALIYUN_AK_ID"],
            "access_key_secret": env["ALIYUN_AK_SECRET"],
        }
        cfg["dns"] = {
            "domain": env.get("DDNS_DOMAIN", ""),
            "rr": env.get("DDNS_RR", "@"),
            "ttl": env.get("DDNS_TTL", "600"),
        }
        cfg["notify"] = {
            "enabled": env.get("DDNS_NOTIFY_ENABLED", "false"),
            "webhook": env.get("DDNS_WEBHOOK", ""),
            "recv_id": env.get("DDNS_RECV_ID", ""),
            "recv_type": env.get("DDNS_RECV_TYPE", "user"),
        }
        logging.getLogger("ddns").info("配置文件不可读，已回退至环境变量")
        return cfg

    return None


def main():
    log = setup_logger()

    cfg = load_config()
    if cfg is None:
        log.error("配置不可用：%s 不存在且未提供环境变量", CONFIG_PATH)
        return 1

    ak_id = cfg.get("aliyun", "access_key_id", fallback="").strip()
    ak_secret = cfg.get("aliyun", "access_key_secret", fallback="").strip()
    domain = cfg.get("dns", "domain", fallback="").strip()
    rr = cfg.get("dns", "rr", fallback="@").strip()
    ttl = cfg.get("dns", "ttl", fallback="600").strip()
    notify = cfg.getboolean("notify", "enabled", fallback=False)
    webhook = cfg.get("notify", "webhook", fallback="").strip()
    recv_id = cfg.get("notify", "recv_id", fallback="").strip()
    recv_type = cfg.get("notify", "recv_type", fallback="user").strip()

    if not all([ak_id, ak_secret, domain]):
        log.error("配置缺失：access_key_id / access_key_secret / domain 必须填写")
        return 1

    def notify_msg(msg):
        if notify:
            yunhu_notify(webhook, recv_id, recv_type, msg, log)

    current_ip = get_public_ip(log)
    if not current_ip:
        log.error("所有公网 IP 源均获取失败")
        notify_msg("【DDNS】获取公网 IP 失败，本轮跳过")
        return 1

    last_ip = read_last_ip()
    log.info("当前公网 IP: %s（本地记录: %s）", current_ip, last_ip or "无")

    dns = AliyunDNS(ak_id, ak_secret, log)

    try:
        _, records = dns.list_records(domain, rr, "A")
    except Exception as e:
        log.error("查询解析记录失败: %s", e)
        notify_msg(f"【DDNS】查询解析记录失败：{e}")
        return 1

    if records:
        rec = records[0]
        cur_value = rec.get("Value", "")
        log.info("现有 A 记录: %s -> %s", rr, cur_value)
        if cur_value == current_ip:
            log.info("解析已是目标 IP，无需更新")
            write_last_ip(current_ip)
            return 0
        try:
            dns.update_record(rec["RecordId"], rr, current_ip, ttl, "A")
        except Exception as e:
            log.error("更新记录失败: %s", e)
            notify_msg(f"【DDNS】更新解析失败：{e}")
            return 1
        write_last_ip(current_ip)
        notify_msg(f"【DDNS】解析已更新\n域名：{rr}.{domain}\n旧 IP：{cur_value}\n新 IP：{current_ip}")
        return 0

    # 无记录，新增
    try:
        dns.add_record(domain, rr, current_ip, ttl, "A")
    except Exception as e:
        log.error("新增记录失败: %s", e)
        notify_msg(f"【DDNS】新增解析失败：{e}")
        return 1
    write_last_ip(current_ip)
    notify_msg(f"【DDNS】已创建解析\n域名：{rr}.{domain}\nIP：{current_ip}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
