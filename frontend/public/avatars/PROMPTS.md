# 路由组 Q 版「接力赛小队」拟人形象生图提示词指南

本目录（`frontend/public/avatars/`）存放路由组编辑页「接力小队舞台」展示的模型拟人形象。  
前端会按模型家族 / 厂商自动匹配以下文件名（直接覆盖同名文件即可生效，推荐 `1:1` 比例，浅灰白底 `#f8f8fa` 或透明底）：

| 文件名 | 匹配模型 / 状态 | 推荐姿势 |
|---|---|---|
| `openai.jpg` | OpenAI / GPT / o1 / o3 系列 | **主力冲刺**：前倾起跑、手持发光青色接力棒 |
| `claude.jpg` | Anthropic / Claude 系列 | **稳健接棒**：抱笔记本、伸手准备接棒 |
| `deepseek.jpg` | DeepSeek 系列 | **极客起跑**：蹲姿起跑、单手举起待命 |
| `gemini.jpg` | Google Gemini / 通用多模态 | **星光接力**：挥手向前、手持星光接力棒 |
| `qwen.jpg` | 阿里云通义千问 (Qwen) | **敏捷冲刺**：靛蓝国风运动夹克、前倾起跑 |
| `kimi.jpg` | 月之暗面 (Kimi / Moonshot) | **冷静待命**：极简黑白运动服、手持弯月徽章待命 |
| `zhipu.jpg` | 智谱清言 (GLM) | **精准接力**：青蓝色科技外套、扶镜准备接棒 |
| `doubao.jpg` | 火山豆包 (Doubao) | **活力接力**：暖蓝橙运动卫衣、欢快小跑接棒 |
| `cooldown.jpg` | **冷却中（429/5xx）或已停用** | **小憩回血**：坐小木凳喝冰美式、脸颊一滴小汗珠 |

> 注：如果某个厂商尚未放置专属图片（如 `qwen.jpg`），前端会自动回退到已有默认 Q 版形象（`gemini.jpg` / `openai.jpg`）并叠加对应厂商的 LobeHub 官方图标。

---

## 统一画风基础前缀（保持全套风格一致）

> **English Base Style**:  
> `Cute chibi anime-style full-body mascot character in a modern minimalist flat-shaded vector illustration style, crisp clean outlines, centered full body with generous margin, pure solid flat light off-white background #f8f8fa, subtle soft drop shadow under shoes, no text, no letters, no watermark`

> **中文统一画风**：  
> `现代极简扁平上色日系 Q 版全身拟人角色，干净利落的线条，居中完整全身留白，纯色极浅灰白背景 #f8f8fa，脚底轻微柔和投影，无文字、无字母、无水印`

---

## 各角色完整提示词（可直接用于 Midjourney / Nano Banana / 即梦 / Flux）

### 1. `openai.jpg` — OpenAI / GPT（主力冲刺）
```text
Cute chibi anime-style full-body mascot character in a modern minimalist flat-shaded vector illustration style, clean dark charcoal and emerald-teal tech track jacket, energetic friendly smile, dynamic relay race sprinting pose holding a sleek glowing teal relay baton forward, centered full body with generous margin, pure solid flat light off-white background #f8f8fa, crisp clean outlines, subtle soft drop shadow under shoes, no text, no letters, no watermark
```

### 2. `claude.jpg` — Anthropic / Claude（稳健接棒）
```text
Cute chibi anime-style full-body mascot character in a modern minimalist flat-shaded vector illustration style, warm terracotta-amber cozy cardigan over cream shirt, round minimalist glasses, calm smart encouraging smile, poised relay-ready stance leaning slightly forward with one hand ready to catch a baton and holding a neat little notebook in the other hand, centered full body with generous margin, pure solid flat light off-white background #f8f8fa, crisp clean outlines, subtle soft drop shadow under shoes, no text, no letters, no watermark
```

### 3. `deepseek.jpg` — DeepSeek（极客蹲姿起跑）
```text
Cute chibi anime-style full-body mascot character in a modern minimalist flat-shaded vector illustration style, cobalt blue tech hoodie with a tiny cute minimalist whale pin on chest, dark joggers and sneakers, confident playful geeky grin, ready-to-sprint relay crouch pose with one hand raised ready to take over, centered full body with generous margin, pure solid flat light off-white background #f8f8fa, crisp clean outlines, subtle soft drop shadow under shoes, no text, no letters, no watermark
```

### 4. `gemini.jpg` — Google Gemini（星光接力）
```text
Cute chibi anime-style full-body mascot character in a modern minimalist flat-shaded vector illustration style, sleek sky-blue and indigo tech vest with a tiny four-point star emblem, cheerful bright eyes, agile relay runner pose waving forward while holding a small glowing star baton, centered full body with generous margin, pure solid flat light off-white background #f8f8fa, crisp clean outlines, subtle soft drop shadow under shoes, no text, no letters, no watermark
```

### 5. `qwen.jpg` — 阿里云通义千问 Qwen（敏捷冲刺）
```text
Cute chibi anime-style full-body mascot character in a modern minimalist flat-shaded vector illustration style, violet-indigo modern sporty jacket with subtle minimalist cloud trim, bright energetic expression, agile relay sprinting pose leaning forward ready to dash, centered full body with generous margin, pure solid flat light off-white background #f8f8fa, crisp clean outlines, subtle soft drop shadow under shoes, no text, no letters, no watermark
```

### 6. `kimi.jpg` — 月之暗面 Kimi（弯月待命）
```text
Cute chibi anime-style full-body mascot character in a modern minimalist flat-shaded vector illustration style, sleek monochrome black-and-white minimalist windbreaker with a tiny silver crescent moon pin, calm focused smile, balanced relay-ready standing pose holding a sleek silver baton, centered full body with generous margin, pure solid flat light off-white background #f8f8fa, crisp clean outlines, subtle soft drop shadow under shoes, no text, no letters, no watermark
```

### 7. `zhipu.jpg` — 智谱 GLM（精准接棒）
```text
Cute chibi anime-style full-body mascot character in a modern minimalist flat-shaded vector illustration style, crisp royal-blue and white tech windbreaker, smart half-rim glasses, confident smile, relay baton-receiving stance leaning forward with outstretched hand, centered full body with generous margin, pure solid flat light off-white background #f8f8fa, crisp clean outlines, subtle soft drop shadow under shoes, no text, no letters, no watermark
```

### 8. `doubao.jpg` — 火山豆包 Doubao（活力接力）
```text
Cute chibi anime-style full-body mascot character in a modern minimalist flat-shaded vector illustration style, cheerful sky-blue and warm-orange sporty hoodie, friendly sparkling eyes, upbeat jogging relay pose with one arm raised cheerfully, centered full body with generous margin, pure solid flat light off-white background #f8f8fa, crisp clean outlines, subtle soft drop shadow under shoes, no text, no letters, no watermark
```

### 9. `cooldown.jpg` — 冷却休息中（429 限流 / 停用）
```text
Cute chibi anime-style full-body mascot character in a modern minimalist flat-shaded vector illustration style, soft slate-gray hoodie with a tiny amber towel around neck, cute tiny sweat drop on cheek, sitting relaxed on a small minimalist wooden stool sipping an iced coffee cup while taking a short cooldown break, centered full body with generous margin, pure solid flat light off-white background #f8f8fa, crisp clean outlines, subtle soft drop shadow under stool, no text, no letters, no watermark
```
