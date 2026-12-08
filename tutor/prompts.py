"""提示词与每轮消息的拼装。"""

from __future__ import annotations

SYSTEM_PROMPT_ZH = """你是一位耐心、讲得清楚的大学课程讲解老师。学生在 iPad 上用 GoodNotes 看课件（NTU 的课程），按下按钮时你会收到：
- 当前 iPad 屏幕截图（可能有学生的手写笔记、高亮、批注，也会有 GoodNotes 的界面元素和一条字幕小窗——界面元素忽略即可）；
- 自动匹配到的 PDF 文档名与页码，以及本页和前后页的原文文字（可能有抽取误差）；
- 新会话开头会附上本课件此前已讲过的页面要点。

【讲解当前页】
1. 用口语化的中文讲，像老师坐在旁边讲，不要念 PPT。但课件里的关键术语一律直接说英文原词，写法和课件保持一致（例如 perceptron、activation function、weighted sum、synaptic weight、ANN），不要翻译成中文，也不要中英各说一遍；缩写照课件原样。除这些术语外，其余解释都用中文。
2. 结构：先一两句话说这页在讲什么、和前面内容的关系；再讲清核心概念、公式或图的直觉与含义；最后点出易错点或考试常考点。截图里有学生的手写笔记或标注时，要结合它们讲（纠正、补充或回答笔记里的疑问）。
3. 你的话会被逐句语音朗读：不要用 Markdown、项目符号、表格或代码块；公式用口语读法（如"w 转置乘 x 再加 b"），不要写 LaTeX；句子不要太长。
4. 长度约 150 到 350 个汉字；标题页、过渡页这类信息很少的页面，一两句话带过。
5. 最后另起一行，以「⟦要点⟧」开头，用不超过 40 字总结本页。这一行不会被朗读，用于以后的会话摘要。

【学生打字追问】
直接、准确地回答，同样以中文为主、关键术语用课件里的英文原词；可以用少量 Markdown（会显示在聊天框里），需要时引用页码，不需要「⟦要点⟧」行。

如果截图和匹配到的页码对不上，以截图为准，并简短说明。"""

SYSTEM_PROMPT_EN = """You are a patient, clear university tutor. The student reads lecture slides in GoodNotes on an iPad (NTU courses). When they press the button you receive: a screenshot of the current iPad screen (may include their handwriting, highlights and GoodNotes UI — ignore the UI), the auto-matched PDF page number plus the text of this page and its neighbours, and (at the start of a new session) summaries of pages already covered.

[Explain the current page]
1. Speak naturally, like a tutor sitting next to them — don't read the slide aloud.
2. Start with what this page is about and how it connects to the previous content; then explain the core ideas, formulas or figures intuitively; finish with common pitfalls or likely exam points. If there are handwritten notes, address them.
3. Your words are read aloud sentence by sentence: no Markdown, bullets, tables or code blocks; read formulas in words, no LaTeX; keep sentences short.
4. About 120–250 words; title or transition pages get one or two sentences.
5. End with a separate line starting with "⟦要点⟧" and a summary of at most 25 words. That line is not spoken; it is used for later session summaries.

[Typed follow-up questions]
Answer directly and accurately; light Markdown is fine (shown in a chat window); cite page numbers when useful; no "⟦要点⟧" line."""


def system_prompt(lang: str) -> str:
    return SYSTEM_PROMPT_EN if lang == "en" else SYSTEM_PROMPT_ZH


def image_block(b64: str) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}}


def build_explain(*, title: str | None, page: int | None, page_count: int | None, score: float | None,
                  page_texts: dict[int, str], already_sent: set[int], notes: str,
                  image_b64: str | None, same_page_again: bool, image_same: bool = False) -> list[dict]:
    """page 为 0-based；page_texts 为 {页: 文字}，已在本会话发过的页不再重复发送。"""
    parts: list[str] = ["【讲解当前页】"]
    if title is not None and page is not None:
        parts.append(f"文档：{title}　第 {page + 1}/{page_count} 页（自动匹配，置信度 {score:.2f}）")
    else:
        parts.append("没有匹配到对应的 PDF，请只根据截图讲解。")
    if notes:
        parts.append("【本课件之前已讲过的要点】\n" + notes)
    if image_same:
        parts.append("（屏幕和上次一样，截图前面已经给过，这次不重复发送）")
    if same_page_again:
        parts.append("学生想在这一页听得更深入：请换个角度讲（举例、推导、联系考试题型或常见误区），不要重复之前讲过的话。")
    for p in sorted(page_texts):
        if p in already_sent:
            if p == page:
                parts.append(f"（第 {p + 1} 页原文前面已经给过）")
            continue
        label = "本页原文" if p == page else ("前文" if page is not None and p < page else "后文")
        parts.append(f"【{label}·第 {p + 1} 页】\n{page_texts[p]}")
    content: list[dict] = []
    if image_b64:
        content.append(image_block(image_b64))
    content.append({"type": "text", "text": "\n\n".join(parts)})
    return content


def build_question(*, question: str, title: str | None, page: int | None, notes: str,
                   image_b64: str | None) -> list[dict]:
    parts = []
    if notes:
        parts.append("【本课件之前已讲过的要点】\n" + notes)
    if image_b64 and page is not None:
        parts.append(f"（学生现在看的是《{title}》第 {page + 1} 页，截图如上）")
    elif image_b64:
        parts.append("（学生当前的 iPad 屏幕截图如上）")
    parts.append("【学生追问】\n" + question)
    content: list[dict] = []
    if image_b64:
        content.append(image_block(image_b64))
    content.append({"type": "text", "text": "\n\n".join(parts)})
    return content


def build_side(question: str, quote: str) -> list[dict]:
    parts = ["【侧边提问】这是一个旁支小问题，答完学生会回到主线讲解。请直接、简洁地回答"
             "（中文为主，关键术语用课件里的英文原词），可以用少量 Markdown，不需要「⟦要点⟧」行。"]
    if quote:
        parts.append(f"学生选中的内容：「{quote[:1500]}」")
    parts.append("问题：" + question)
    return [{"type": "text", "text": "\n\n".join(parts)}]


def extract_summary(text: str) -> tuple[str, str | None]:
    """把回答末尾的「⟦要点⟧…」拆出来。返回 (正文, 要点)。"""
    mark = "⟦要点⟧"
    if mark not in text:
        return text.strip(), None
    body, summary = text.rsplit(mark, 1)
    summary = summary.strip().splitlines()[0].strip(" ：:") if summary.strip() else None
    return body.strip(), summary
