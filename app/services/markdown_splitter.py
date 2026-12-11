import re

heading_pattern = re.compile(r"^(#{1,6})\s+(.+)$") #识别标题
r"""
r"..." 保留正则里的反斜杠。`^` 和 $ 限定从行首匹配到行尾，
`(#{1,6})` 捕获 1 到 6 个 #，
`\s+` 要求后面有空白，
`(.+)` 捕获标题文字
"""
MAX_CHUNK_CHARS = 800
CHUNK_OVERLAP_CHARS = 100
SPLIT_SEPARATORS = ["\n\n", "\n", "。", "！", "？", "；", "，", " "]

def split_by_markdown_headings(content: str) -> list[dict]:
    sections = [] #保存结果
    current_lines:list[str] = [] #缓存当前段的行
    current_heading_path: str|None = None #例："退货政策>适用范围>特殊商品"
    heading_stack: list[tuple[int,str]] = []

    def flush_current() -> None:
        """.strip() 去掉整段文本首尾的空白"""
        text = "\n".join(current_lines).strip()
        if text:
            sections.append({"heading_path":current_heading_path,  "content":text})
            current_lines.clear()

    for line in content.splitlines():
        match = heading_pattern.match(line.strip())
        """
        例： print(match)
        得到 <re.Match object; span=(0, 7), match='## 退款期限'>
        """
        """正文则不执行if，将正文继续缓存进current_lines这个str列表"""
        if match is not None:
            """遇到标题行，将缓存的所有行保存为text，并加入结果sections"""
            flush_current()
            """level是#的个数决定的"""
            level = len(match.group(1))
            title = match.group(2)
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop() #当前标题更高级的时候，弹出旧标题，因为旧标题已经参与构建了current_heading_path
            heading_stack.append((level,title))
            current_heading_path = ">".join(heading for _,heading in heading_stack)
            """_是个变量名，惯例上表示这个值接下来用不到。"""
        current_lines.append(line)
    flush_current()
    return sections
    
"""接收一个字符串 text 和一个正整数 max_chunk_chars，返回一个字符串列表。每块最多包含指定数量的字符，最后一块可以更短。"""
def _split_by_window(text: str, max_chunk_chars: int) -> list[str]:
    if max_chunk_chars <= 0:
        raise ValueError("max_chunk_chars must be positive")
    chunks: list[str] = []
    start = 0
    
    while start < len(text):
        end = start + max_chunk_chars
        chunks.append(text[start:end])
        start = end
    return chunks
    
"""接收一个字符串列表和一个整数，返回加过重叠的字符串列表""" 
def _add_overlap(chunks: list[str], overlap_chars: int) -> list[str]:
    if overlap_chars <= 0 or len(chunks) <= 1:
        return chunks
    overlapped: list[str] = [chunks[0],]
    """`enumerate()` 是内置函数，接收可迭代对象和起始编号，返回一个逐次产出 (编号, 元素) 的对象"""
    for index, chunk in enumerate(chunks[1:], start = 1):
        previous = chunks[index - 1]
        """previous = "ABC"、重叠长度为 4 的情况。原来的 len(previous) - overlap_chars 算出 -1，Python 会把它当成倒数第一个字符的位置，因此只取到 "C" """
        overlap = previous[-overlap_chars:]
        overlapped.append((overlap + chunk).strip())
    return overlapped        
    
"""返回值是按原顺序排列的字符串列表,递归"""
def _split_by_separators(
    text: str, #本次要处理的文本
    separators: list[str], #是按尝试顺序排列的分隔符列表
    max_chunk_chars: int, #是判断文本是否需要继续拆分的字符数阈值
    overlap_chars: int, #是给相邻切片补充的上下文长度，传 0 就关闭重叠
) -> list[str]:
    if len(text) <= max_chunk_chars:
        return [text]
    if not separators:
        return _split_by_window(text, max_chunk_chars)
    separator = separators[0]
    remaining = separators[1:]

    parts = text.split(separator)
    
    if len(parts) == 1:
        return _split_by_separators(text, remaining, max_chunk_chars, overlap_chars)
    """结果列表"""
    chunks: list[str] = []
    current = ""
    for part in parts:
        """没有current就把candidate设置为part"""
        candidate = current + separator + part if current else part
        """如果拼接结果装得下"""
        if len(candidate) <= max_chunk_chars:
            current = candidate
        else:
            """装不下，将current交给下一层递归，继续用没分割完的分割符分隔"""
            if current:
                """将递归返回的值加在chunks后"""
                chunks.extend(
                _split_by_separators(current, remaining, max_chunk_chars, overlap_chars)
                )
            current = part
    if current:
        chunks.extend(
            _split_by_separators(current, remaining, max_chunk_chars, overlap_chars)
        )

    return _add_overlap(chunks, overlap_chars)
    
    
def split_markdown_with_fallback(content: str) -> list[dict]:
    chunks: list[dict] = []
    sections = split_by_markdown_headings(content)
    for section in sections:
         heading_path = section["heading_path"]
         split_contents = _split_by_separators(section["content"],SPLIT_SEPARATORS,MAX_CHUNK_CHARS,CHUNK_OVERLAP_CHARS,)
         for split_content in split_contents:
             chunks.append({
                 "heading_path": heading_path,
                 "content": split_content.strip(),
             })
    return chunks
    
    
    
    
    
    
    
    
