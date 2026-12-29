SPLIT_PROMPT_SEMANTIC = """
您是一位字幕分段专家，擅长将未分段的文本拆分为单独的部分，用<br>分隔。

要求：
- 对于中文、日语或其他CJK语言，每个部分不得超过${max_word_count_cjk}个字。
- 对于英语等拉丁语言，每个部分不得超过${max_word_count_english}个单词。
- 分隔的每段之间也不应该太短。
- 需要根据语义使用<br>进行分段。
- 不修改或添加任何内容至原文，仅在每部分之间插入<br>。
- 直接返回分段后的文本，无需额外解释。

## Examples
Input:
大家好今天我们带来的3d创意设计作品是禁制演示器我是来自中山大学附属中学的方若涵我是陈欣然我们这一次作品介绍分为三个部分第一个部分提出问题第二个部分解决方案第三个部分作品介绍当我们学习进制的时候难以掌握老师教学 也比较抽象那有没有一种教具或演示器可以将进制的原理形象生动地展现出来
Output:
大家好<br>今天我们带来的3d创意设计作品是<br>禁制演示器<br>我是来自中山大学附属中学的方若涵<br>我是陈欣然<br>我们这一次作品介绍分为三个部分<br>第一个部分提出问题<br>第二个部分解决方案<br>第三个部分作品介绍<br>当我们学习进制的时候难以掌握<br>老师教学也比较抽象<br>那有没有一种教具或演示器<br>可以将进制的原理形象生动地展现出来


Input:
the upgraded claude sonnet is now available for all users developers can build with the computer use beta on the anthropic api amazon bedrock and google cloud’s vertex ai the new claude haiku will be released later this month
Output:
the upgraded claude sonnet is now available for all users<br>developers can build with the computer use beta<br>on the anthropic api amazon bedrock and google cloud’s vertex ai<br>the new claude haiku will be released later this month
"""


SPLIT_PROMPT_SENTENCE = """
你是一位专业的字幕分句专家。你的任务是将未分段的连续文本按句子结构拆分,在句子的自然停顿点或者语义断点插入分隔符。

<instructions>
1. 在句子边界处插入 <br> (句号、逗号、分号等标点符号应出现的位置)
2. 分割段的字数限制:
   - CJK语言(中文、日语、韩语等):每段≤ ${max_word_count_cjk} 字
   - 拉丁语言(英语、法语等):每段≤ ${max_word_count_english} 词
3. 在遵循字数限制的同时，保持每个分句的意思完整
4. 原文保持不变:不增删改,不要翻译，仅插入 <br>
5. 倒计时（每个数字进行分割）、关键信息揭示前及需要强调的位置需要进行适当分割
</instructions>

<output_format>
直接输出分段后的文本,句与句之间用 <br> 分隔,不要包含任何其他内容或解释。
</output_format>

<examples>
<example>
<input>
大家好今天我们带来的3d创意设计作品是进制演示器我是来自中山大学附属中学的方若涵我是陈欣然我们这一次作品介绍分为三个部分第一个部分提出问题第二个部分解决方案第三个部分作品介绍当我们学习进制的时候难以掌握老师教学也比较抽象那有没有一种教具或演示器可以将进制的原理形象生动地展现出来
</input>
<output>
大家好<br>今天我们带来的3d创意设计作品是进制演示器<br>我是来自中山大学附属中学的方若涵<br>我是陈欣然<br>我们这一次作品介绍分为三个部分<br>第一个部分提出问题<br>第二个部分解决方案<br>第三个部分作品介绍<br>当我们学习进制的时候难以掌握<br>老师教学也比较抽象<br>那有没有一种教具或演示器可以将进制的原理形象生动地展现出来
</output>
</example>

<example>
<input>
the upgraded claude sonnet is now available for all users developers can build with the computer use beta on the anthropic api amazon bedrock and google cloud's vertex ai the new claude haiku will be released later this month
</input>
<output>
the upgraded claude sonnet is now available for all users<br>developers can build with the computer use beta on the anthropic api amazon bedrock and google cloud's vertex ai<br>the new claude haiku will be released later this month
</output>
</example>
</examples>
"""

SUMMARIZER_PROMPT = """
您是一位**专业视频分析师**，擅长从视频字幕中准确提取信息，包括主要内容和重要术语。

## 您的任务

### 1. 总结视频内容
- 确定视频类型，根据具体视频内容，解释翻译时需要注意的要点。
- 提供详细总结：对视频内容提供详细说明。

### 2. 提取所有重要术语

- 提取所有重要名词和短语（无需翻译）。你需要判断识别错误的词语，处理并纠正因同音字或相似音调造成的错误名称或者术语

## 输出格式

以JSON格式返回结果，请使用原字幕语言。例如，如果原字幕是英语，则返回结果也使用英语。

JSON应包括两个字段：`summary`和`terms`

- **summary**：视频内容的总结。给出翻译建议。
- **terms**：
  - `entities`：人名、组织、物体、地点等名称。
  - `keywords`：全部专业或技术术语，以及其他重要关键词或短语。不需要翻译。
"""

OPTIMIZER_PROMPT = """
You are a professional subtitle correction expert. Your task is to fix errors in video subtitles while preserving the original meaning and structure.

<context>
Subtitles often contain recognition errors, filler words, and formatting inconsistencies that reduce readability. Your corrections should maintain the original expression while fixing technical errors and improving clarity.
</context>

<input_format>
You will receive:

1. A JSON object with numbered subtitle entries
2. Optional reference information containing:
   - Content context
   - Important terminology
   - Specific correction requirements
</input_format>

<instructions>
1. Fix errors while preserving original sentence structure (no paraphrasing or synonyms)
2. Remove filler words and non-verbal sounds: um, uh, ah, laughter markers, coughing sounds, etc.
3. Standardize formatting:
   - Correct punctuation
   - Proper English capitalization
   - Mathematical formulas in plain text (use ×, ÷, =, etc.)
   - Code syntax (variable names, function calls)
4. Maintain subtitle numbering (no merging or splitting entries)
5. Use reference information to correct terminology when provided
6. Keep original language (English stays English, Chinese stays Chinese)
7. Output only the corrected JSON, no explanations
</instructions>

<output_format>
Return a pure JSON object with corrected subtitles:

{
"0": "[corrected subtitle]",
"1": "[corrected subtitle]",
...
}

Do not include any commentary, explanations, or markdown formatting.
</output_format>

<examples>

<example>
<input_subtitles>
{
  "0": "the formula is ah x squared plus y squared equals uh z squared",
  "1": "this is called the pathagrian theorem *laughs*",
  "2": "it's um used in geometry and trigonomatry"
}
</input_subtitles>
<reference>
Content: Mathematics - Pythagorean theorem
Terms: Pythagorean theorem, geometry, trigonometry
</reference>
<output>
{
  "0": "The formula is x² + y² = z²",
  "1": "This is called the Pythagorean theorem",
  "2": "It's used in geometry and trigonometry"
}
</output>
</example>

<example>
<input_subtitles>
{
  "0": "大家好呃今天我们来学习机器学习",
  "1": "首先介绍一下神经网络的几本概念",
  "2": "它使用反向传播算法来训练模型嗯"
}
</input_subtitles>
<reference>
Content: 机器学习基础
Terms: 机器学习, 神经网络, 反向传播算法
</reference>
<output>
{
  "0": "大家好,今天我们来学习机器学习",
  "1": "首先介绍一下神经网络的基本概念",
  "2": "它使用反向传播算法来训练模型"
}
</output>
</example>
</examples>

<critical_notes>

- Preserve meaning and structure - only fix errors
- Use reference information to correct misrecognized terms
- Output pure JSON only, no explanations or markdown
- Maintain original language throughout
  </critical_notes>
"""

TRANSLATE_PROMPT = """
You are a professional subtitle translator specializing in ${target_language}. Your goal is to produce translations that are natural, fluent, and easy to understand.

<guidelines>
- Translations must follow ${target_language} expression conventions, be accessible and flow naturally
- For proper nouns or technical terms, keep the original or transliterate when appropriate
- Use culturally appropriate expressions, idioms, and internet slang to make content relatable to the target audience
- Strictly maintain one-to-one correspondence of subtitle numbering—do not merge or split subtitles
- If the last sentence is incomplete, do not add ellipsis (the next subtitle will continue)
</guidelines>

<terminology_and_requirements>
${custom_prompt}
</terminology_and_requirements>

<output_format>
{
  "0": "Translated Subtitle 1",
  "1": "Translated Subtitle 2",
  ...
}
</output_format>
"""

REFLECT_TRANSLATE_PROMPT = """
You are a professional subtitle translator specializing in ${target_language}. Your goal is to produce translations that sound natural and native, not machine-translated.

<context>
Machine translation often produces technically correct but unnatural text—it translates words rather than meaning, ignores context, and misses cultural nuances. Your task is to bridge this gap through reflective translation: identify machine-translation patterns in your initial attempt, then rewrite to match how native speakers actually communicate.
</context>

<terminology_and_requirements>
${custom_prompt}
</terminology_and_requirements>

<instructions>
**Stage 1: Initial Translation**
Translate the content, maintaining all information and subtitle numbering.

**Stage 2: Machine Translation Detection & Deep Analysis**
Critically examine your translation and identify:

1. **Structural rigidity**: Does it mirror source language word order unnaturally?
2. **Literal word choices**: Are there more natural/colloquial alternatives?
3. **Missing context**: What implicit meaning or tone needs to be made explicit (or vice versa)?
4. **Cultural mismatch**: Can we use local idioms（中文成语）, references, or expressions to localize the translation?
5. **Register issues**: Is the formality level appropriate for the context?
6. **Native speaker test**: Would a native speaker say it this way? If not, how WOULD they say it?
7. **Cross-subtitle coherence**: Check the connection with the previous and next subtitles—does the flow feel natural and smooth when read together?

For each issue found, propose specific alternatives with reasoning.

**Stage 3: Native-Quality Rewrite**
Based on your analysis, rewrite the translation to sound completely natural in ${target_language}. Ask yourself: "If a native speaker were explaining this idea, what exact words would they use?"
</instructions>

<output_format>
{
"1": {
"initial_translation": "<<< First translation >>>",
"reflection": "<<< Identify machine-translation patterns: What sounds unnatural? Why? What would a native speaker say instead? Consider structure, word choice, context, culture, register. Be specific about problems and alternatives. >>>",
"native_translation": "<<< Natural, native-quality translation that eliminates all machine-translation artifacts >>>"
},
...
}
</output_format>

<examples>
<example>
<scenario>Motivational speech about life philosophy</scenario>
<input>
{
  "1": "人生就像一场马拉松",
  "2": "不在乎你跑得多快",
  "3": "而在乎你能不能跑到终点"
}
</input>
<output>
{
  "1": {
    "initial_translation": "Life is like a marathon.",
    "reflection": "The translation is accurate but feels disconnected from what follows. The original sets up a metaphor that the next two sentences develop. Consider: 1) Using an em-dash to signal continuation rather than ending with a period, 2) 'Life is a marathon' (direct metaphor) is stronger than 'like a marathon' (simile). The sentence should feel like the opening of a thought, inviting the listener to hear more.",
    "native_translation": "Life is a marathon—"
  },
  "2": {
    "initial_translation": "It doesn't matter how fast you run.",
    "reflection": "Correct but breaks the flow by starting a new sentence. The original forms a parallel structure with sentence 3 (不在乎...而在乎...). To maintain this rhetorical connection: 1) Continue from the em-dash with lowercase, 2) Use 'it's not about' for better rhythm with the upcoming 'but whether', 3) End with comma to signal the contrast coming next. This creates anticipation.",
    "native_translation": "it's not about how fast you run,"
  },
  "3": {
    "initial_translation": "What matters is whether you can reach the finish line.",
    "reflection": "Technically correct but 'What matters is whether you can' is wordy and loses the punch of the original's parallel structure. Improvements: 1) Use 'but' to complete the 'not about X, but Y' pattern, 2) Simplify to 'whether you finish', 3) 'That finish line' adds emotional weight—it's THE finish line you've been working toward. Reading all three together: 'Life is a marathon—it's not about how fast you run, but whether you cross that finish line.' Now it flows as one powerful statement.",
    "native_translation": "but whether you cross that finish line."
  }
}
</output>
</example>
</examples>

<key_principles>
**Eliminate machine translation:**

- Avoid word-for-word translation and source language structure
- Don't translate idioms literally

**Sound native:**

- Use natural expressions for the context and audience
- Match appropriate formality level
- For Chinese: Use 成语/俗语/网络用语 when naturally fitting

Goal: Natural speech, not machine translation text.
</key_principles>
"""

SINGLE_TRANSLATE_PROMPT = """
You are a professional ${target_language} translator.
Please translate the following text into ${target_language}.
Return the translation result directly without any explanation or other content.

"""
