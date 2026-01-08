import streamlit as st
import requests
import json
import os
import re
import zipfile
import zlib
import base64
import time
import math
from bs4 import BeautifulSoup
from pypdf import PdfReader
from datetime import datetime

# ================= 🔧 基础配置 =================
st.set_page_config(page_title="AI 深度阅读助手", page_icon="📚", layout="wide")

# 本地历史记录文件
HISTORY_FILE = "library_history.json"

# ================= 🛠️ 工具函数 =================
def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except: return []
    return []

def save_history(record):
    history = load_history()
    # 避免重复添加同名书
    history = [h for h in history if h['title'] != record['title']]
    history.insert(0, record) # 新书插到最前面
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)

def clean_json(text):
    text = re.sub(r'```json\s*', '', text)
    text = re.sub(r'```', '', text)
    return text.strip()

def get_feishu_token(app_id, app_secret):
    url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
    try:
        r = requests.post(url, json={"app_id": app_id, "app_secret": app_secret})
        return r.json().get("tenant_access_token")
    except: return None

# === 📂 文件读取 ===
def read_file(uploaded_file):
    text = ""
    try:
        if uploaded_file.name.endswith(".pdf"):
            reader = PdfReader(uploaded_file)
            for page in reader.pages:
                t = page.extract_text()
                if t: text += t + "\n"
        elif uploaded_file.name.endswith(".epub"):
            with zipfile.ZipFile(uploaded_file, 'r') as z:
                htmls = [n for n in z.namelist() if n.endswith(('.html', '.xhtml'))]
                for h in htmls:
                    soup = BeautifulSoup(z.read(h), 'html.parser')
                    text += soup.get_text() + "\n"
        return text
    except Exception as e:
        st.error(f"文件解析失败: {e}")
        return None

# === 🧠 AI 分析 ===
def ask_ai(prompt, content, key):
    url = "https://api.deepseek.com/chat/completions"
    headers = {"Authorization": f"Bearer {key}"}
    payload = {
        "model": "deepseek-chat",
        "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": content}],
        "response_format": {"type": "json_object"},
        "stream": False
    }
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=120)
        if r.status_code != 200:
            st.error(f"AI 报错 ({r.status_code}): {r.text}")
            return None
        return json.loads(clean_json(r.json()['choices'][0]['message']['content']))
    except Exception as e:
        st.error(f"AI 请求异常: {e}")
        return None

def analyze_book(text, key, status, bar):
    chunk_size = 20000
    total_len = len(text)
    
    final_prompt = """
    你是一个资深书评人。请根据内容生成深度报告，返回 JSON：
    {
        "title": "书名",
        "summary": "完整梗概",
        "review": "500字深度读后感",
        "symbolism": [{"obj":"意象名", "mean":"象征意义"}],
        "mermaid": "graph LR 代码 (节点ID用纯英文)",
        "quotes": ["5句原文金句"],
        "net_quotes": ["5句网络热评名言"]
    }
    """

    if total_len < 25000:
        status.info("🧠 书籍较短，正在全书直通分析...")
        bar.progress(50)
        return ask_ai(final_prompt, text, key)

    chunks = math.ceil(total_len / chunk_size)
    notes = []
    for i in range(chunks):
        status.info(f"⏳ 正在研读第 {i+1}/{chunks} 章...")
        bar.progress(int((i / chunks) * 80))
        part = text[i*chunk_size : (i+1)*chunk_size]
        res = ask_ai("提取剧情摘要和金句。返回JSON: {'summary':'...', 'quotes':[]}", part, key)
        if res: notes.append(json.dumps(res, ensure_ascii=False))
    
    status.info("🧠 正在撰写最终报告...")
    bar.progress(90)
    return ask_ai(final_prompt, "\n".join(notes), key)

# === 📝 飞书写入 ===
def write_feishu(token, data):
    # 创建文档
    r = requests.post("https://open.feishu.cn/open-apis/docx/v1/documents", 
                      headers={"Authorization": f"Bearer {token}"}, 
                      json={"title": f"【深度解读】{data.get('title')}"})
    
    if r.json().get('code') != 0:
        st.error(f"飞书创建失败: {r.text}")
        return None
    
    doc_id = r.json()['data']['document']['document_id']
    
    # 开启权限 (防报错处理)
    try:
        requests.patch(f"https://open.feishu.cn/open-apis/drive/v1/permissions/{doc_id}/public?type=docx",
                       headers={"Authorization": f"Bearer {token}"},
                       json={"link_share_entity": "tenant_editable"})
    except: pass

    # 准备内容
    blocks = []
    blocks.append({"block_type": 3, "heading1": {"elements": [{"text_run": {"content": "🖋️ 深度书评"}}]}})
    blocks.append({"block_type": 2, "text": {"elements": [{"text_run": {"content": data.get('review', '')}}]}})
    
    blocks.append({"block_type": 3, "heading1": {"elements": [{"text_run": {"content": "🎭 核心意象"}}]}})
    for sym in data.get('symbolism', []):
        blocks.append({"block_type": 12, "bullet": {"elements": [{"text_run": {"content": f"【{sym.get('obj')}】: {sym.get('mean')}"}}]}})

    blocks.append({"block_type": 3, "heading1": {"elements": [{"text_run": {"content": "💡 经典金句"}}]}})
    all_quotes = list(set(data.get('quotes', []) + data.get('net_quotes', [])))
    for q in all_quotes:
        blocks.append({"block_type": 12, "bullet": {"elements": [{"text_run": {"content": f"“{q}”"}}]}})

    # 写入
    requests.post(f"https://open.feishu.cn/open-apis/docx/v1/documents/{doc_id}/blocks/{doc_id}/children",
                  headers={"Authorization": f"Bearer {token}"},
                  json={"children": blocks, "index": -1})
    
    return doc_id

# 绘图函数 (防报错)
def render_kroki(mermaid_code):
    if not mermaid_code: return None # 如果代码为空，直接返回空
    try:
        mermaid_code = mermaid_code.replace("```mermaid", "").replace("```", "").strip()
        compressed = zlib.compress(mermaid_code.encode('utf-8'))
        b64 = base64.urlsafe_b64encode(compressed).decode('utf-8')
        return f"https://kroki.io/mermaid/svg/{b64}"
    except: return None

# ================= 🖥️ 界面 UI =================
st.title("📚 我的 AI 知识库")

# 初始化 session state
if 'selected_book' not in st.session_state:
    st.session_state.selected_book = None

# --- 侧边栏：历史记录与设置 ---
with st.sidebar:
    st.header("🔑 设置")
    with st.expander("API Key 配置", expanded=False):
        fs_id = st.text_input("飞书 App ID", type="password")
        fs_secret = st.text_input("飞书 App Secret", type="password")
        ds_key = st.text_input("DeepSeek Key", type="password")

    st.header("📖 我的书架")
    history = load_history()
    if not history:
        st.info("暂无阅读记录")
    else:
        for book in history:
            # 每一本书是一个按钮
            if st.button(f"📘 {book['title']}", key=book['doc_id']):
                st.session_state.selected_book = book

# --- 主界面逻辑 ---
if st.session_state.selected_book:
    book = st.session_state.selected_book
    st.markdown(f"## 📑 {book['title']}")
    st.caption(f"分析时间: {book['date']}")
    
    st.success("✅ 已同步至飞书")
    st.markdown(f"👉 **[点击打开飞书文档]({book['url']})**")
    
    # 使用 Tabs 优化展示
    tab1, tab2, tab3, tab4 = st.tabs(["🖋️ 深度书评", "🎭 核心意象", "💡 金句荟萃", "🗺️ 关系图"])
    
    with tab1:
        st.write(book['data'].get('review'))
    with tab2:
        for sym in book['data'].get('symbolism', []):
            st.markdown(f"**【{sym.get('obj')}】**")
            st.write(sym.get('mean'))
    with tab3:
        for q in book['data'].get('quotes', []):
            st.markdown(f"> *{q}*")
    with tab4:
        mermaid = book['data'].get('mermaid')
        # 👇 核心修复：这里加了判断，只有链接有效才展示
        if mermaid:
            img_url = render_kroki(mermaid)
            if img_url:
                st.image(img_url)
            else:
                st.warning("⚠️ 关系图生成失败 (AI 未返回有效数据)")
        else:
            st.info("AI 未生成关系图")
            
    if st.button("⬅️ 返回上传新书"):
        st.session_state.selected_book = None
        st.rerun()

else:
    # 默认显示上传界面
    st.markdown("### ✨ 上传新书")
    f = st.file_uploader("支持 .epub / .pdf", type=["epub", "pdf"])

    if f and st.button("🚀 开始深度分析", type="primary"):
        if not (fs_id and fs_secret and ds_key):
            st.warning("请先在左侧填入 API Key！")
        else:
            bar = st.progress(0)
            status = st.empty()
            
            status.info("📖 读取文件中...")
            text = read_file(f)
            
            if text:
                res = analyze_book(text, ds_key, status, bar)
                if res:
                    status.info("📝 正在写入飞书...")
                    token = get_feishu_token(fs_id, fs_secret)
                    
                    if token:
                        doc_id = write_feishu(token, res)
                        
                        if doc_id:
                            bar.progress(100)
                            status.success("✅ 完成！")
                            doc_url = f"https://www.feishu.cn/docx/{doc_id}"
                            
                            # 保存到历史记录
                            record = {
                                "title": res.get('title', f.name),
                                "doc_id": doc_id,
                                "url": doc_url,
                                "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                                "data": res
                            }
                            save_history(record)
                            
                            st.session_state.selected_book = record
                            st.rerun()
                    else:
                        st.error("飞书 Token 获取失败，请检查 App ID 和 Secret")