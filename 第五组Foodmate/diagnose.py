# -*- coding: utf-8 -*-
"""
Foodmate 一键诊断 —— 运行它，把控制台内容截图发我（密钥已脱敏，可放心截图）
运行方法：PyCharm 里右键 Run diagnose.py
"""
import os
import json
import urllib.request
import urllib.error
import recipe_bot

LINE = "=" * 56
print(LINE)
print("  Foodmate 一键诊断（密钥只显示头尾，不会泄露完整 Key）")
print(LINE)

print("[1] 你正在运行的脚本位置：")
print("   ", os.path.abspath(__file__))
print("[2] 实际加载的核心模块位置：")
print("   ", os.path.abspath(recipe_bot.__file__))
print("[3] 程序读到的密钥：")
print("   ", recipe_bot.key_preview())
print("    来源：", recipe_bot.KEY_SOURCE)

print("[4] 当前文件夹里的相关文件：")
folder = os.path.dirname(os.path.abspath(__file__))
for name in sorted(os.listdir(folder)):
    if name.endswith(".py") or "key" in name.lower():
        print("    -", name)

print("[5] 用这把 Key 真实调用百炼：")
payload = {
    "model": recipe_bot.MODEL,
    "messages": [{"role": "user", "content": "只回复两个字：收到"}],
    "max_tokens": 10,
}
req = urllib.request.Request(
    recipe_bot.URL,
    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + recipe_bot.API_KEY,
    },
    method="POST",
)
try:
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    print("    [成功] 模型回复：", result["choices"][0]["message"]["content"])
    print("    >>> 说明 Key 有效、网络通。若网页仍报错，多半是网页服务没重启。")
except urllib.error.HTTPError as e:
    body = e.read().decode("utf-8", "ignore")
    print("    [失败] HTTP 错误：", e.code)
    print("    平台返回：", body[:300])
    if e.code == 401:
        print("    >>> 说明这把 Key 被百炼拒绝：去控制台确认它是否启用、没被删除。")
except Exception as e:
    print("    [失败] 其他错误：", repr(e))
    print("    >>> 说明网络不通，检查网络或代理设置。")
print(LINE)
print("把以上全部内容截图发我即可。")
