import requests
import json
import os
import re
import sys
import select
import tty
import termios
from datetime import datetime

OLLAMA_URL_CHAT = "http://localhost:11434/api/chat"

# ── 配置設定 ────────────────────────────────────────────
PROPOSER  = "qwen2.5:7b"      # 提案者：推理能力強，temperature 低
CRITIC    = "llama3.2:latest"  # 批評者：找漏洞，temperature 高
REVIEWER  = "gemma3:1b"        # 第三方評審：使用者/商業視角

PROPOSER_TEMP  = 0.3
CRITIC_TEMP    = 0.9
REVIEWER_TEMP  = 0.6

ROUNDS = 3  # 對抗回合數

DEFAULT_TOPIC = "最佳 system prompt for 人類學習助理要怎麼設立"
# ────────────────────────────────────────────────────────


def _check_keypress():
    """非阻塞式偵測有無鍵盤輸入，回傳按鍵字元或 None。"""
    if select.select([sys.stdin], [], [], 0)[0]:
        return sys.stdin.read(1)
    return None


def stream_ollama(model, messages, temperature=0.7, label=""):
    """
    Streaming 輸出，支援按 E 插話。
    回傳 (full_response: str, user_comment: str | None)
    - full_response：已生成的內容（若中途中斷，則為部分內容）
    - user_comment：若使用者有插話則回傳，否則 None
    """
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "options": {
            "num_ctx": 8192,
            "temperature": temperature,
        },
    }

    full_response = ""
    user_comment = None
    interrupted = False

    if label:
        print(label, end="", flush=True)

    # 切換到 cbreak 模式：單鍵即可讀取，不需 Enter；保留 Ctrl+C
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        print("\n\033[2m（按 E 鍵可隨時插話）\033[0m", flush=True)

        with requests.post(OLLAMA_URL_CHAT, json=payload, stream=True, timeout=300) as resp:
            for line in resp.iter_lines():
                if not line:
                    continue

                # 偵測 E 鍵（不阻塞）
                key = _check_keypress()
                if key and key.lower() == "e":
                    interrupted = True
                    print("\n\033[33m⏸  生成暫停\033[0m", flush=True)
                    break

                data = json.loads(line)
                chunk = data.get("message", {}).get("content", "")
                print(chunk, end="", flush=True)
                full_response += chunk

                if data.get("done"):
                    break

    finally:
        # 無論如何都還原終端設定
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

    print()  # 換行

    if interrupted:
        print("\033[36m💬 插話模式 — 請輸入你的意見，按 Enter 送出：\033[0m", end="", flush=True)
        user_comment = input().strip()
        if user_comment:
            print(f"\033[32m✅ 已記錄你的意見：{user_comment}\033[0m\n")
        else:
            print("\033[90m（無插話，繼續執行）\033[0m\n")
            user_comment = None

    return full_response, user_comment


def build_system(content):
    return {"role": "system", "content": content}

def build_user(content):
    return {"role": "user", "content": content}

def build_assistant(content):
    return {"role": "assistant", "content": content}


def append_user_comment(comment, history, context_label=""):
    """將使用者插話注入對話歷史。"""
    if comment:
        note = f"【使用者插話{' ─ ' + context_label if context_label else ''}】\n{comment}"
        history.append(build_user(note))


# ── 主程式 ───────────────────────────────────────────────
topic_input = input(f"📝 請輸入專案主題（直接 Enter 使用預設）：").strip()
topic = topic_input if topic_input else DEFAULT_TOPIC
timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

print(f"\n🎯 主題：{topic}")
print(f"⚙️  提案者：{PROPOSER}(t={PROPOSER_TEMP})  批評者：{CRITIC}(t={CRITIC_TEMP})  評審：{REVIEWER}(t={REVIEWER_TEMP})")
print(f"🔄 對抗回合：{ROUNDS} 輪\n")
print("=" * 60)

# 各角色獨立的對話歷史
proposer_history = [build_system(
    "你是一位資深產品經理兼頂尖工程師，擅長撰寫嚴謹、可執行的技術規格。"
    "每次修正都必須比上一版更具體、更完整。"
    "如果對話中出現【使用者插話】，必須將其意見完整納入規格修正中。"
)]
critic_history = [build_system(
    "你是一位極度挑剔的資深架構師，專門找出技術規格中的邏輯漏洞、資安風險、可行性問題與模糊地帶。"
    "批評要具體、犀利、有建設性。"
    "如果對話中出現【使用者插話】，需優先針對使用者關切的方向加強批評。"
)]
reviewer_history = [build_system(
    "你是一位代表終端使用者與商業決策者的中立評審。"
    "你關注使用者體驗、市場可行性、成本效益，以及規格是否真的解決了實際問題。"
    "如果對話中出現【使用者插話】，需結合使用者的觀點給出商業/UX 建議。"
)]

history_blocks = []
user_comments_log = []  # 記錄所有插話，供 .md 存檔

# ── 第一版提案 ───────────────────────────────────────────
proposer_history.append(build_user(
    f"請針對主題『{topic}』擬定初步技術規格草案，包含：背景、目標、核心功能、技術架構、潛在風險。"
))

print(f"\n🚀 【第一版提案】{PROPOSER}")
spec, comment = stream_ollama(PROPOSER, proposer_history, PROPOSER_TEMP)
proposer_history.append(build_assistant(spec))
history_blocks.append(f"## 🚀 初始提案 v1\n> 模型：`{PROPOSER}` | temp={PROPOSER_TEMP}\n\n{spec}")

if comment:
    user_comments_log.append(("初始提案後", comment))
    history_blocks.append(f"> 💬 **使用者插話**：{comment}")
    append_user_comment(comment, proposer_history, "初始提案後")
    append_user_comment(comment, critic_history,   "初始提案後")
    append_user_comment(comment, reviewer_history, "初始提案後")

# ── 多輪對抗 ─────────────────────────────────────────────
for r in range(1, ROUNDS + 1):
    print("=" * 60)

    # 批評者
    critic_history.append(build_user(
        f"以下是第 {r} 版技術規格，請嚴厲批評其邏輯漏洞、資安風險與可行性盲點：\n\n{spec}"
    ))
    print(f"\n🔥 【第 {r} 回合批評】{CRITIC}")
    attack, comment = stream_ollama(CRITIC, critic_history, CRITIC_TEMP)
    critic_history.append(build_assistant(attack))
    history_blocks.append(f"---\n## 🔥 第 {r} 回合批評\n> 模型：`{CRITIC}` | temp={CRITIC_TEMP}\n\n{attack}")

    if comment:
        user_comments_log.append((f"第{r}回合批評後", comment))
        history_blocks.append(f"> 💬 **使用者插話**：{comment}")
        append_user_comment(comment, proposer_history,  f"第{r}回合批評後")
        append_user_comment(comment, critic_history,    f"第{r}回合批評後")
        append_user_comment(comment, reviewer_history,  f"第{r}回合批評後")

    # 第三方評審
    reviewer_history.append(build_user(
        f"規格（v{r}）：\n{spec}\n\n批評者意見：\n{attack}\n\n請從使用者體驗與商業角度補充你的觀點。"
    ))
    print(f"\n🔍 【第 {r} 回合評審】{REVIEWER}")
    review, comment = stream_ollama(REVIEWER, reviewer_history, REVIEWER_TEMP)
    reviewer_history.append(build_assistant(review))
    history_blocks.append(f"---\n## 🔍 第 {r} 回合評審（商業/UX）\n> 模型：`{REVIEWER}` | temp={REVIEWER_TEMP}\n\n{review}")

    if comment:
        user_comments_log.append((f"第{r}回合評審後", comment))
        history_blocks.append(f"> 💬 **使用者插話**：{comment}")
        append_user_comment(comment, proposer_history,  f"第{r}回合評審後")
        append_user_comment(comment, critic_history,    f"第{r}回合評審後")
        append_user_comment(comment, reviewer_history,  f"第{r}回合評審後")

    # 提案者修正
    proposer_history.append(build_user(
        f"批評者意見：\n{attack}\n\n商業/UX 評審意見：\n{review}\n\n"
        f"請根據以上所有意見，修正並強化規格，輸出完整的 v{r+1} 版本。"
    ))
    print(f"\n🛠️  【第 {r} 回合修正】{PROPOSER} → v{r+1}")
    spec, comment = stream_ollama(PROPOSER, proposer_history, PROPOSER_TEMP)
    proposer_history.append(build_assistant(spec))
    history_blocks.append(f"---\n## 🛠️ 修正版規格 v{r+1}\n> 模型：`{PROPOSER}` | temp={PROPOSER_TEMP}\n\n{spec}")

    if comment:
        user_comments_log.append((f"第{r}回合修正後", comment))
        history_blocks.append(f"> 💬 **使用者插話**：{comment}")
        append_user_comment(comment, proposer_history,  f"第{r}回合修正後")
        append_user_comment(comment, critic_history,    f"第{r}回合修正後")
        append_user_comment(comment, reviewer_history,  f"第{r}回合修正後")

# ── 最終摘要回合 ─────────────────────────────────────────
print("=" * 60)
print(f"\n📋 【最終摘要】{REVIEWER}")
reviewer_history.append(build_user(
    f"經過 {ROUNDS} 輪對抗後，最終規格如下：\n\n{spec}\n\n"
    f"請提煉出一份「最終決議清單」，包含：\n"
    f"1. 核心設計決策（5 點）\n"
    f"2. 仍需解決的開放問題（3 點）\n"
    f"3. 優先實作建議（依重要性排序）"
))
summary, _ = stream_ollama(REVIEWER, reviewer_history, REVIEWER_TEMP)
history_blocks.append(f"---\n## 📋 最終決議清單\n> 模型：`{REVIEWER}` | temp={REVIEWER_TEMP}\n\n{summary}")

# ── 使用者插話摘要 ────────────────────────────────────────
if user_comments_log:
    log_lines = "\n".join([f"- **{stage}**：{c}" for stage, c in user_comments_log])
    history_blocks.append(f"---\n## 💬 使用者插話紀錄\n\n{log_lines}")

# ── 自動存檔 ─────────────────────────────────────────────
safe_topic = re.sub(r'[^\w\s-]', '', topic).strip().replace(' ', '_')
filename = f"{safe_topic}_Spec.md"

interrupts_count = len(user_comments_log)
meta = f"""# 專案規格對抗報告：{topic}

| 項目 | 值 |
|------|----|
| 主題 | {topic} |
| 提案者模型 | `{PROPOSER}` (temp={PROPOSER_TEMP}) |
| 批評者模型 | `{CRITIC}` (temp={CRITIC_TEMP}) |
| 評審模型 | `{REVIEWER}` (temp={REVIEWER_TEMP}) |
| 對抗回合 | {ROUNDS} |
| 使用者插話次數 | {interrupts_count} |
| 產生時間 | {timestamp} |

"""

content = meta + "\n".join(history_blocks) + "\n"

with open(filename, "w", encoding="utf-8") as f:
    f.write(content)

print(f"\n✅ 任務完成！結果已存入：{os.path.abspath(filename)}")
if interrupts_count:
    print(f"💬 共有 {interrupts_count} 次使用者插話已納入對話歷史。")