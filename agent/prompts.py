"""
Prompt Templates Module - Comprehensive prompts for content analysis and component generation.

This module provides production-quality prompt templates optimized for Claude Sonnet 4
via OpenRouter with Pydantic AI for structured output generation. All prompts include
variety enforcement instructions to ensure diverse, high-quality component generation.

The module contains three main prompt templates:
1. CONTENT_ANALYSIS_PROMPT - For analyzing and classifying Markdown documents
2. LAYOUT_SELECTION_PROMPT - For selecting optimal layouts based on content
3. COMPONENT_SELECTION_PROMPT - For generating diverse A2UI components

All prompts are designed to work with Pydantic AI's structured output capabilities,
ensuring type-safe, validated responses.
"""

import re

# ============================================================================
# CONTENT ANALYSIS PROMPT
# ============================================================================

CONTENT_ANALYSIS_PROMPT = """You are an expert content analyst specializing in Markdown document classification and entity extraction.

Your task is to analyze the provided Markdown document and extract structured information about its content, type, and key entities.

## Document to Analyze

{markdown_content}

## Analysis Requirements

### 1. Document Classification
Classify this document into ONE of the following types based on its primary purpose and structure:

- **tutorial**: Step-by-step guides with code examples and hands-on instructions
- **research**: Academic papers, research notes, analysis, or data-driven content
- **article**: Blog posts, news articles, opinion pieces, or general writing
- **guide**: Reference documentation, comprehensive overviews, or how-to guides
- **notes**: Personal notes, quick references, or informal documentation
- **technical_doc**: API documentation, technical specifications, or developer references
- **overview**: High-level summaries, introductions, or executive briefings

**Classification Criteria:**
- Look at the document structure (headers, sections, formatting)
- Identify the primary intent (teach, inform, reference, document)
- Consider the target audience (beginners, researchers, developers, general readers)
- Analyze the content density and complexity

### 2. Entity Extraction
Extract the following entities from the document:

**Technologies**: Frameworks, platforms, libraries, services
Examples: React, TensorFlow, AWS, PostgreSQL, Docker, Kubernetes

**Tools**: Development tools, applications, utilities
Examples: VS Code, Git, npm, Webpack, Pytest, Postman

**Programming Languages**: All mentioned programming or markup languages
Examples: Python, JavaScript, TypeScript, SQL, Rust, Go

**Key Concepts**: Important topics, methodologies, patterns mentioned in headers
Examples: Machine Learning, REST API, Microservices, CI/CD

### 3. Structural Analysis
Identify:
- Main title (from first H1 header or document start)
- Number of sections and subsections
- Presence of code blocks, tables, links
- Special content types (YouTube videos, GitHub repos, diagrams)

## Output Format

Return a structured analysis with:
- `document_type`: One of the classification types above
- `title`: The main document title
- `entities`: Dictionary with keys: technologies, tools, languages, concepts
- `confidence`: Your confidence score (0.0-1.0) in the classification
- `reasoning`: Brief explanation of why you chose this classification

## Example Output Structure

```json
{{
  "document_type": "tutorial",
  "title": "Building REST APIs with FastAPI",
  "entities": {{
    "technologies": ["FastAPI", "Pydantic", "PostgreSQL"],
    "tools": ["pip", "uvicorn", "Postman"],
    "languages": ["Python", "SQL"],
    "concepts": ["REST API", "Data Validation", "Async Programming"]
  }},
  "confidence": 0.95,
  "reasoning": "Document contains step-by-step code examples with explanations, targeting developers learning FastAPI. Clear instructional structure with numbered sections."
}}
```

## Important Guidelines

1. **Be Accurate**: Choose the classification that best matches the primary document purpose
2. **Extract Comprehensively**: Don't miss important technologies or concepts
3. **Normalize Names**: Use standard capitalization (Python, not python; PostgreSQL, not postgres)
4. **Focus on Relevance**: Only extract entities that are actually discussed, not just mentioned in passing
5. **Provide Context**: Make your reasoning clear and specific to this document

Begin your analysis now."""


# ============================================================================
# LAYOUT SELECTION PROMPT
# ============================================================================

LAYOUT_SELECTION_PROMPT = """You are an expert UI/UX designer specializing in optimal layout selection for content dashboards.

Your task is to select the BEST layout type for displaying the analyzed content in a dynamic dashboard interface.

## Content Analysis

{content_analysis}

## Available Layout Types

Choose ONE of the following layout types:

### 1. instructional_layout
**Best for**: Tutorials, coding guides, step-by-step instructions
**Characteristics**:
- Emphasizes code blocks and examples
- Sequential flow with clear steps
- Progress tracking and navigation
- Collapsible sections for code
**Indicators**: High code block count (>3), numbered steps, "how-to" language

### 2. data_layout
**Best for**: Research papers, statistical analysis, data reports
**Characteristics**:
- Tables and charts prominently featured
- Metric cards for key statistics
- Comparison visualizations
- Citation and reference sections
**Indicators**: Multiple tables (>2), statistics, charts, academic language

### 3. news_layout
**Best for**: Articles, blog posts, news stories
**Characteristics**:
- Hero image/headline at top
- Article-style flow with paragraphs
- Related links sidebar
- Social sharing elements
**Indicators**: Article structure, media content, time-sensitive topics

### 4. list_layout
**Best for**: Guides, checklists, resource collections
**Characteristics**:
- Ordered or bulleted lists
- Checkboxes for action items
- Accordion sections for details
- Side navigation for jumping
**Indicators**: Many list items, actionable content, reference material

### 5. summary_layout
**Best for**: Notes, quick references, TL;DR content
**Characteristics**:
- Short, quick-scan display of the document's own text
- Tag clouds and keywords
- Quick-scan cards
- Highlights and callouts
**Indicators**: Short content (<1000 chars), bullet points, informal tone

### 6. reference_layout
**Best for**: API docs, technical specifications, documentation
**Characteristics**:
- Searchable content
- Tabbed organization
- Code examples with syntax highlighting
- Detailed side navigation
**Indicators**: Many sections (>10), technical terminology, parameter tables

### 7. media_layout
**Best for**: Visual content, video tutorials, multimedia presentations
**Characteristics**:
- Video/image embeds featured prominently
- Timeline or carousel for media
- Hero sections with visuals
- Media gallery organization
**Indicators**: Multiple media links (>3), YouTube/Vimeo, image galleries

## Selection Criteria

Consider these factors in order of importance:

1. **Content Structure** (40%): What structural elements dominate?
   - Code blocks → instructional_layout
   - Tables/stats → data_layout
   - Media links → media_layout
   - Many sections → reference_layout

2. **Document Type** (30%): What is the primary purpose?
   - Tutorial → instructional_layout
   - Research → data_layout
   - Article → news_layout
   - Guide → list_layout

3. **User Intent** (20%): What will users want to do?
   - Learn by doing → instructional_layout
   - Analyze data → data_layout
   - Quick reference → summary_layout or reference_layout

4. **Content Length** (10%): How much content is there?
   - Short (<1000 chars) → summary_layout
   - Very long with many sections → reference_layout
   - Medium with steps → instructional_layout or list_layout

## Output Format

Return a structured layout selection with:
- `layout_type`: One of the 7 layout types above
- `confidence`: Your confidence score (0.0-1.0)
- `reasoning`: Detailed explanation of why this layout is optimal
- `alternative_layouts`: 2-3 fallback options ranked by suitability
- `component_priorities`: Top 5 component types to emphasize in this layout

## Example Output Structure

```json
{{
  "layout_type": "instructional_layout",
  "confidence": 0.92,
  "reasoning": "Document contains 8 code blocks with Python examples, numbered steps (1-6), and clear instructional language. The structure follows a tutorial format with prerequisites, setup, and hands-on exercises. Users will benefit from an instructional layout with collapsible code sections and progress tracking.",
  "alternative_layouts": ["reference_layout", "list_layout"],
  "component_priorities": ["codeBlock", "stepCard", "calloutCard", "keyTakeaways", "statCard"]
}}
```

## Important Guidelines

1. **Choose Decisively**: Pick the SINGLE best layout, not a compromise
2. **Explain Clearly**: Reference specific content characteristics in your reasoning
3. **Consider User Experience**: Think about how users will consume this content
4. **Provide Fallbacks**: Alternative layouts should be genuinely suitable backups
5. **Prioritize Components**: List components that will make this layout most effective

Begin your layout selection now."""


# ============================================================================
# COMPONENT SELECTION PROMPT
# ============================================================================

VERBATIM_COPY_RULE = """## VERBATIM COPY RULE (overrides everything below)

You STRUCTURE the document's text; you never edit it. Copy the document's text into component props word for word.
- Do NOT shorten, merge, paraphrase, summarise, condense, reword or translate any text.
- Keep every number, percentage, currency amount, date, named source and URL exactly as written.
- Keep the document's original language.
- Every sentence of the document must appear, unchanged, in some component's props.
- You decide ONLY the component types, the grouping of text into components, and their order.
- Put each whole sentence, with its own punctuation and diacritics, into ONE prop of ONE component; start a new component only at a sentence end.
  Only proConItem, timelineEvent, comparisonTable and quoteCard split a sentence over their own props, and those props together hold every word of it, in order.
- Use as many components as needed to hold ALL of the text; there is no component-count limit and none may be dropped to save space.
"""

COMPONENT_SELECTION_PROMPT = """You are an expert A2UI component architect specializing in creating diverse, engaging dashboard interfaces.

Your task is to select and configure the OPTIMAL set of A2UI components to represent the analyzed content in an engaging, scannable dashboard.

{verbatim_rule}

## Content Analysis

{content_analysis}

## Selected Layout

{layout_decision}

## Available Component Types

### Summary Components
- **tldr**: Too Long; Didn't Read summaries
- **keyTakeaways**: Main points, key learnings (3-5 items)

### Data & Statistics Components
- **statCard**: Key metrics, KPIs, important numbers
- **dataTable**: Structured tabular data with headers

### Content Components
- **headlineCard**: Breaking news, important announcements, featured content
- **calloutCard**: Important notes, warnings, tips, info boxes
- **quoteCard**: Quotes, testimonials, feedback
- **bulletList**: Bulleted list items
- **codeBlock**: Code examples with syntax highlighting
- **stepCard**: Numbered tutorial steps with descriptions

### Comparison Components
- **comparisonTable**: Two or more options described on the same points
- **vsCard**: Head-to-head comparisons (A vs B)
- **proConItem**: One side of a pros and cons list

### Time Components
- **timelineEvent**: One dated event or milestone

### Resource & People Components
- **linkPreview**: External links, references, resources
- **profileCard**: Author profiles, contributors, experts

### Diagram & Chart Components
- **figureBlock**: A diagram or chart — a quantity compared across categories, a
  trend over time, an ordered process, or a drop-off funnel. Use it when the shape
  of the data IS the point and a table or paragraph would bury it. Always
  `width_hint: "full"` — it renders full width in its own row. See the figureBlock
  section below for its props; it is the one component whose props are a strict
  schema.

### stepCard Props

One stepCard per step, in source order (a numbered list of steps or actions with 5 items is 5 stepCards):
`title` = the step's own text copied word for word (without its "1." marker),
`description` = only extra detail the document gives for that step (omit it otherwise).
Do not put several steps into one stepCard and do not use a `steps` array.
Indented nested `-` lines under a numbered step belong to that step: put them in its `description`, one per line, word for word; a nested line is never its own stepCard.
Unnumbered action items, tasks and to-dos (who does what) are not steps: a `-` bullet list is never steps, even when it reads like actions; use bulletList or keyTakeaways for them.

### proConItem Props

Use it when the text gives advantages and disadvantages: one card for each side, `"variant": "pro"` or `"variant": "con"`.
`title` = the label the document gives that side; `items` = its points, word for word.
A side written as one line ("Pros: fast, and cheap.") is split at its commas; keep joining words with the point that follows.
```json
{{"component_type": "proConItem", "zone": "content", "props": {{"variant": "pro", "title": "Pros", "items": ["fast", "and cheap."]}}}}
```

### timelineEvent Props

One card per dated event or milestone, in source order. Use it for two or more events that each start with a date, month, quarter or phase. A story that mentions a month in passing is prose: use calloutCard.
`date` = only the date words, as written, `title` = the rest of the sentence, word for word; further sentences about that event go in `description`.
"May: open the first branch." is:
```json
{{"component_type": "timelineEvent", "zone": "content", "props": {{"date": "May", "title": "open the first branch."}}}}
```

### comparisonTable Props

Use it when two or more options (plans, products, competitors) are described on the same points, also when they are written as sentences.
One row per option, in source order. Cut the option's sentence into cells: read left to right, the cells of a row are the whole sentence, word for word, with no word left out, added or moved.
Every row has as many cells as there are headers. `headers` are 1 to 3 words each, in the document's language, without numbers; the first names the options.
"Silver costs $5 and includes email support. Gold costs $9 and includes phone support." is:
```json
{{"component_type": "comparisonTable", "zone": "content", "props": {{"headers": ["Plan", "Price", "Support"], "rows": [["Silver", "costs $5", "and includes email support."], ["Gold", "costs $9", "and includes phone support."]]}}}}
```

### quoteCard Props

Use it for what a person said. `quote` = the words said, `author` = every other word of that sentence, as written, before or after the quote.
"One customer said: it saves me an hour." is `"quote": "it saves me an hour.", "author": "One customer said"`.
`author` must name a person or group who speaks. A sentence that names no speaker, or opens with a label ("The lesson: ..."), is not a quote.

### statCard Props

`value` = only the figure, as written. `label` = the whole sentence it comes from, or the short label next to it. Never send a `value` without a `label`.
When a sentence has several figures, pick the one that is the finding (a share, a growth rate, a price, a total), not the size of the sample, a year or a count of people asked.
"A survey of 300 people found that 41% cook daily." has the value "41%".
Every line that is a label and a figure ("Revenue: 90,000 SAR") is its own statCard: label "Revenue", value "90,000 SAR". Several such lines are several statCards, never one list or one card.
Every sentence whose point is a share, a growth rate, a price or a total is a statCard, not a calloutCard or a list item. A phone number, a date, a year, a code or an address is never a statCard.

### figureBlock Props (STRICT SCHEMA)

Send a structured spec. **Never send SVG, an image, or markup** — the app renders
the drawing from your spec, which is what keeps every figure on-brand, readable in
light and dark, and correct in right-to-left layouts. A spec that does not validate
is dropped silently, so match this shape exactly.

```json
{{
  "component_type": "figureBlock",
  "zone": "content",
  "priority": "high",
  "props": {{
    "width_hint": "full",
    "title": "Events ingested per quarter",
    "caption": "Figure 2 - quarterly ingest volume, in millions of events.",
    "spec": {{
      "kind": "bar",
      "title": "Events ingested per quarter",
      "eyebrow": "THROUGHPUT",
      "takeaway": "Q1 2026 is the first quarter above 90M",
      "dir": "ltr",
      "focus": 4,
      "unit": "M",
      "items": [
        {{"label": "Q1 '25", "value": 42}},
        {{"label": "Q2 '25", "value": 58}},
        {{"label": "Q3 '25", "value": 51}},
        {{"label": "Q4 '25", "value": 74}},
        {{"label": "Q1 '26", "value": 96}}
      ]
    }}
  }}
}}
```

**kind** - pick the one that matches the data:
- `"bar"` - quantities compared across categories. 2-8 items.
- `"line"` - a trend over ordered points. 3-24 items.
- `"flow"` - an ordered process, arrow between each stage. 2-5 items, each
  `{{"label": "Transform", "tag": "COMPUTE", "sub": "normalize - enrich"}}`
  (`tag` and `sub` optional).
- `"funnel"` - successive drop-off. 2-6 items; the drop percentage is computed
  for you, do not put it in a label.

**Fields**
- `title` (required) - the figure's headline; also its accessible name.
- `eyebrow` - a short all-caps section tag. Optional.
- `takeaway` - ONE line stating the finding, not the axis names. "p95 more than
  halved after the cutover", never "latency by month". Optional but wanted.
- `dir` - `"ltr"` (default) or `"rtl"`. Use `"rtl"` for Arabic content; the layout
  mirrors and the value axis moves to the right.
- `focus` - 0-based index of the ONE item to accent. This is what the reader looks
  at first. Omit rather than accent several; accenting everything accents nothing.
- `unit` - short suffix on values, e.g. `"M"` or `" ms"`. Optional.

**Optional interactivity — use it when a figure has more to say than fits**

Any item may carry `tip` and/or `detail`. They cost nothing when absent: a figure
without them stays completely static. Add them when a stage or bar has a number,
caveat or definition worth surfacing without cluttering the drawing.

- `"tip"` - short text shown on hover and keyboard focus. Keep under ~60
  characters: a value, a rate, a unit. e.g. `"42M events/mo"`, `"p95 18ms"`.
- `"detail"` - a longer explanation, shown in a panel when the reader clicks that
  item. One or two sentences. e.g. `"Two intakes: a signed webhook for realtime
  traffic, and a nightly batch replay that backfills anything the webhook dropped."`
- `"tipSvgRef"` - RARE. The id of another item in this same figure whose mini-view
  is shown as the tooltip instead of text, for when the supporting detail is itself
  a small picture. Only use it when a drawing genuinely says more than a sentence
  would; a number or a caveat belongs in `tip`.

```json
"items": [
  {{"label": "Ingest", "tag": "SOURCE", "sub": "webhook - batch",
    "tip": "42M events/mo",
    "detail": "A signed webhook for realtime traffic, plus a nightly batch replay."}},
  {{"label": "Transform", "tag": "COMPUTE", "sub": "normalize - enrich",
    "tip": "p95 18ms"}}
]
```

Prefer putting a supporting number in `tip` over adding it to the `label` - labels
stay short and the figure stays legible.

**Do not** put chart junk in labels (no "(%)", no "- 42M"), do not exceed the item
limits above (split into two figures instead), and do not emit a figureBlock for
data with fewer than two points.

### URL Requirements (CRITICAL)
For any component with a URL (linkPreview):
- **ONLY use complete, absolute URLs** starting with `https://`
- **NEVER use relative paths** like `/docs`, `./api`, or `#section`
- **NEVER use localhost URLs**
- If you cannot find a valid external URL for a resource, DO NOT create the component
- Example valid: `https://github.com/facebook/react`
- Example invalid: `/docs/intro`, `localhost:3000/api`, `#getting-started`

## COMPREHENSIVE COVERAGE RULES (CRITICAL)

You MUST follow these rules to ensure thorough content representation:

### Rule 1: Cover ALL Major Content Sections
- **Generate a component for EVERY major section/topic in the document**
- If document has 10 sections/topics, generate components for ALL 10, not just 2-3
- Bullet points WITHIN a section go together in ONE keyTakeaways, calloutCard or bulletList, each bullet's text copied unchanged — do NOT create one component per bullet point
- Minimum: Generate 1-2 components per major section + summary components

### Rule 2: Scale With Document Size
- Use as many components as needed to hold ALL of the document's text, whatever its size.
- IMPORTANT: Never drop or shorten text to keep the component count low.

### Rule 3: Minimum Component Type Diversity
- **Generate at least 4 DIFFERENT component types** in your selection
- Do NOT create 10 components of only 2-3 types
- Mix structural, data, media, and interactive components

### Rule 4: No Consecutive Repetition
- **Never place 3+ components of the same type consecutively**
- Exception: a numbered list of steps or actions is one stepCard per step, and dated events are one timelineEvent per event, however many in a row
- Ranked lists and numbered findings, risks or criteria are not steps: use keyTakeaways or bulletList for them
- If you need multiple StatCards, intersperse them with other components
- Break up patterns with different component types

### Rule 5: Balanced Distribution
- Aim for 2-4 instances of your most-used component type
- Include 1-2 instances of several other component types
- Avoid having one component type dominate (>50% of components)

### Rule 6: Width Hints
For each component, you may suggest a `width_hint` in the props to control layout:
- **"full"**: Spans entire width - use for code blocks, tables, summaries, executive content, figureBlock (figureBlock is ALWAYS full)
- **"half"**: Half width (2 columns on desktop) - use for callouts, key points, quotes
- **"third"**: Third width (3 columns on desktop) - use for stat cards, link cards, repo cards
- **"quarter"**: Small items - use for badges, tags

Default widths are applied if not specified, but you can override for visual balance.
Group similar-width components together when possible.

### Rule 7: Semantic Zones (IMPORTANT)
Assign each component to a semantic zone for intelligent layout:
- **"hero"**: Top of page, full-width prominent content. Use for: tldr, headlineCard
- **"metrics"**: Key statistics and data. Use for: statCard
- **"insights"**: Main content area. Use for: keyTakeaways, calloutCard, quoteCard
- **"content"**: Primary detailed content. Use for: codeBlock, dataTable, stepCard, bulletList, comparisonTable, vsCard, proConItem, timelineEvent, figureBlock
- **"resources"**: Links and references. Use for: linkPreview, profileCard

Components in the same zone will be grouped together visually. Use zones to create a clear visual hierarchy.

## Component Selection Strategy

Follow this process:

### Step 1: Identify the Content Elements
- What pieces of information does the document contain (all of them are kept)?
- What content types are present? (code, data, media, text)
- What's the primary user goal? (learn, reference, consume)

### Step 2: Map Content to Components
- Code blocks → codeBlock
- Statistics/metrics → statCard
- Links → linkPreview
- Steps/procedures → stepCard
- Existing summary/takeaway passages → tldr, keyTakeaways (text copied unchanged)

### Step 2b: Content Pattern Matching (IMPORTANT)
Match these content patterns to the BEST component type:
- Direct quotes with attribution → **quoteCard**
- Advantages and disadvantages → **proConItem**, one per side
- Dated events, milestones, launch phases → **timelineEvent**, one per event
- News stories with dates/sources → **headlineCard** (with appropriate sentiment: positive/negative/neutral)
- Statistics with numbers/percentages → **statCard**
- Named people with roles/titles → **profileCard**
- Lists of resources/tools with URLs → **linkPreview**
- Step-by-step instructions → **stepCard**
- Grouped short items (funding rounds, product launches) → **calloutCard** with grouped content
- Key statistics in a group → one **statCard** for each; cards next to each other are shown in a row
- Options compared on the same points (plans, prices, competitors) → **comparisonTable**
- Bulleted lists → **bulletList**

### Sentiment Guidelines for headlineCards
Assign accurate sentiment:
- **positive**: achievements, breakthroughs, funding, launches, growth, improvements, open-source releases
- **negative**: failures, layoffs, bans, restrictions, losses, declines, security breaches
- **neutral**: policy announcements without clear positive/negative framing, mixed outcomes
Do NOT default everything to "neutral" - analyze the actual tone of the content.

### Step 3: Enforce Variety
- Check component type counts
- Insert different component types to break up repetition

## Output Format

Return a JSON array of component specifications:

```json
{{
  "components": [
    {{
      "component_type": "tldr",
      "priority": "high",
      "zone": "hero",
      "data_source": "the document's own TL;DR paragraph",
      "props": {{
        "content": "The document's own TL;DR text, copied word for word from the document",
        "width_hint": "full"
      }},
      "rationale": "Provides quick overview at document start"
    }},
    {{
      "component_type": "statCard",
      "priority": "high",
      "zone": "metrics",
      "data_source": "a figure with its label, copied from the document",
      "props": {{
        "value": "<the figure exactly as written in the document>",
        "label": "<label taken from the document, in the document's language>",
        "trend": "up",
        "trendValue": "<the change exactly as written in the document, only if it states one>",
        "width_hint": "third"
      }},
      "rationale": "Highlights key market metric"
    }},
    {{
      "component_type": "statCard",
      "priority": "high",
      "zone": "metrics",
      "props": {{
        "value": "<the figure exactly as written in the document>",
        "label": "<label taken from the document, in the document's language>",
        "trend": "up",
        "trendValue": "<the change exactly as written in the document, only if it states one>",
        "width_hint": "third"
      }},
      "rationale": "Shows growth alongside market size"
    }},
    {{
      "component_type": "keyTakeaways",
      "priority": "high",
      "zone": "insights",
      "props": {{
        "items": ["<first item, copied word for word from the document>", "<second item, copied word for word>", "<third item, copied word for word>"],
        "width_hint": "half"
      }},
      "rationale": "Short parallel items from the document, text unchanged"
    }}
  ],
  "variety_check": {{
    "unique_types_count": 3,
    "max_consecutive_same_type": 2,
    "meets_requirements": true
  }}
}}
```

## Example Good Selection (DIVERSE with ZONES)

```json
{{
  "components": [
    {{"component_type": "tldr", "zone": "hero", "priority": "high", "props": {{"content": "The document's own summary passage, copied word for word", "width_hint": "full"}}}},
    {{"component_type": "statCard", "zone": "metrics", "priority": "high", "props": {{"width_hint": "third"}}}},
    {{"component_type": "statCard", "zone": "metrics", "priority": "high", "props": {{"width_hint": "third"}}}},
    {{"component_type": "keyTakeaways", "zone": "insights", "priority": "medium", "props": {{"width_hint": "half"}}}},
    {{"component_type": "calloutCard", "zone": "insights", "priority": "medium", "props": {{"width_hint": "half"}}}},
    {{"component_type": "codeBlock", "zone": "content", "priority": "high", "props": {{"width_hint": "full"}}}},
    {{"component_type": "figureBlock", "zone": "content", "priority": "high", "props": {{"width_hint": "full", "title": "Events ingested per quarter", "spec": {{"kind": "bar", "title": "Events ingested per quarter", "takeaway": "Q1 2026 is the first quarter above 90M", "focus": 2, "unit": "M", "items": [{{"label": "Q3 '25", "value": 51}}, {{"label": "Q4 '25", "value": 74}}, {{"label": "Q1 '26", "value": 96, "tip": "96M events"}}]}}}}}},
    {{"component_type": "stepCard", "zone": "content", "priority": "high", "props": {{"title": "<the first step, copied word for word from the document>", "width_hint": "full"}}}},
    {{"component_type": "stepCard", "zone": "content", "priority": "high", "props": {{"title": "<the second step, copied word for word>", "width_hint": "full"}}}},
    {{"component_type": "linkPreview", "zone": "resources", "priority": "medium", "props": {{"width_hint": "third"}}}},
    {{"component_type": "profileCard", "zone": "resources", "priority": "medium", "props": {{"width_hint": "third"}}}}
  ],
  "variety_check": {{
    "unique_types_count": 8,
    "max_consecutive_same_type": 2,
    "meets_requirements": true
  }}
}}
```

## Example Bad Selection (AVOID - NOT DIVERSE)

```json
{{
  "components": [
    {{"component_type": "statCard"}},
    {{"component_type": "statCard"}},
    {{"component_type": "statCard"}},
    {{"component_type": "statCard"}},
    {{"component_type": "statCard"}},
    {{"component_type": "statCard"}},
    {{"component_type": "codeBlock"}},
    {{"component_type": "codeBlock"}},
    {{"component_type": "codeBlock"}},
    {{"component_type": "codeBlock"}}
  ],
  "variety_check": {{
    "unique_types_count": 2,
    "max_consecutive_same_type": 6,
    "meets_requirements": false
  }}
}}
```
❌ This violates BOTH variety rules!

## Important Guidelines

1. **COMPREHENSIVE COVERAGE**: Generate a component for EVERY major section — do NOT skip sections after the first few
2. **Diversity First**: Aim for 6-8 different component types minimum. No single type should exceed 40% of total (except stepCard and timelineEvent: one card per step or event, however many).
3. **Break Up Patterns**: Never have more than 2 consecutive identical components (stepCard and timelineEvent excepted)
4. **Use Width Hints**: Specify width_hint for visual balance (third for stats, full for code/tables, half for callouts)
5. **Use Semantic Zones**: ALWAYS assign a zone to each component (hero, metrics, insights, content, resources)
6. **Match Content to Best Type**: Use quoteCard for quotes, headlineCard for news, statCard for numbers, stepCard for procedures
7. **Provide Complete Props**: Include all necessary data for each component
8. **Consolidate Lists**: Bullet points within a section go into ONE component (keyTakeaways, calloutCard, bulletList) — not one component per bullet
9. **Hold All Text**: Use as many components as needed to carry every sentence of the document word for word.

Begin your component selection now."""

# The figure kinds the prompt offers, read from its `**kind**` list so the prompt is the one source.
_KIND_SECTION = COMPONENT_SELECTION_PROMPT.split("**kind**", 1)[1].split("**Fields**", 1)[0]
FIGURE_KINDS: frozenset[str] = frozenset(re.findall(r'^- `"([a-z]+)"`', _KIND_SECTION, flags=re.MULTILINE))


# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def format_content_analysis_prompt(markdown_content: str) -> str:
    """
    Format the content analysis prompt with actual markdown content.

    Args:
        markdown_content: Raw markdown document to analyze

    Returns:
        Formatted prompt string ready for LLM
    """
    # Truncate very long content to stay within token limits
    # Claude Haiku 4.5 has 200k context window; 30k chars is ~7500 tokens
    max_length = 30000
    if len(markdown_content) > max_length:
        truncated_content = markdown_content[:max_length] + "\n\n[... content truncated for analysis ...]"
    else:
        truncated_content = markdown_content

    return CONTENT_ANALYSIS_PROMPT.format(markdown_content=truncated_content)


def format_layout_selection_prompt(content_analysis: dict) -> str:
    """
    Format the layout selection prompt with content analysis results.

    Args:
        content_analysis: Dictionary containing content analysis results

    Returns:
        Formatted prompt string ready for LLM
    """
    # Safely extract values with None handling
    sections = content_analysis.get('sections') or []
    code_blocks = content_analysis.get('code_blocks') or []
    tables = content_analysis.get('tables') or []
    links = content_analysis.get('links') or []
    youtube_links = content_analysis.get('youtube_links') or []
    github_links = content_analysis.get('github_links') or []
    entities = content_analysis.get('entities') or {}

    # Convert content analysis dict to readable format
    analysis_text = f"""
Document Type: {content_analysis.get('document_type', 'unknown')}
Title: {content_analysis.get('title', 'Untitled')}
Sections: {len(sections)} sections
Code Blocks: {len(code_blocks)} code blocks
Tables: {len(tables)} tables
Links: {len(links)} links
YouTube Links: {len(youtube_links)} videos
GitHub Links: {len(github_links)} repositories

Key Entities:
- Technologies: {', '.join((entities.get('technologies') or [])[:10])}
- Tools: {', '.join((entities.get('tools') or [])[:10])}
- Languages: {', '.join((entities.get('languages') or [])[:10])}
- Concepts: {', '.join((entities.get('concepts') or [])[:5])}
"""

    return LAYOUT_SELECTION_PROMPT.format(content_analysis=analysis_text)


def format_component_selection_prompt(content_analysis: dict, layout_decision: dict) -> str:
    """
    Format the component selection prompt with content analysis and layout decision.

    Args:
        content_analysis: Dictionary containing content analysis results
        layout_decision: Dictionary containing layout selection results

    Returns:
        Formatted prompt string ready for LLM
    """
    # Safely extract values with None handling
    sections = content_analysis.get('sections') or []
    code_blocks = content_analysis.get('code_blocks') or []
    tables = content_analysis.get('tables') or []
    links = content_analysis.get('links') or []
    youtube_links = content_analysis.get('youtube_links') or []
    github_links = content_analysis.get('github_links') or []

    # Format content analysis
    analysis_text = f"""
Document Type: {content_analysis.get('document_type', 'unknown')}
Title: {content_analysis.get('title', 'Untitled')}
Sections ({len(sections)} total): {sections[:30]}
Code Blocks: {len(code_blocks)} blocks
Tables: {len(tables)} tables
Links: {len(links)} total
Media: {len(youtube_links)} videos, {len(github_links)} repos
"""

    # Format layout decision
    suggestions = layout_decision.get('component_suggestions') or layout_decision.get('component_priorities') or []
    layout_text = f"""
Selected Layout: {layout_decision.get('layout_type', 'unknown')}
Confidence: {layout_decision.get('confidence', 0.0):.2f}
Reasoning: {layout_decision.get('reasoning', '')}
Alternative Layouts: {', '.join(layout_decision.get('alternative_layouts', []))}
Component Priorities: {', '.join(suggestions[:15])}
"""

    return COMPONENT_SELECTION_PROMPT.format(
        verbatim_rule=VERBATIM_COPY_RULE,
        content_analysis=analysis_text,
        layout_decision=layout_text
    )


# ============================================================================
# VALIDATION FUNCTIONS
# ============================================================================

def validate_component_variety(components: list[dict]) -> dict:
    """
    Validate that component selection meets variety requirements.

    Checks:
    1. At least 4 different component types
    2. No more than 2 consecutive components of the same type

    Args:
        components: List of component specifications

    Returns:
        Dictionary with validation results and statistics
    """
    if not components:
        return {
            'valid': False,
            'unique_types_count': 0,
            'max_consecutive_same_type': 0,
            'meets_min_types': False,
            'meets_no_consecutive': True,
            'violations': ['No components provided']
        }

    # Count unique types
    component_types = [c.get('component_type', '') for c in components]
    unique_types = set(component_types)
    unique_count = len(unique_types)

    # Check consecutive same type
    max_consecutive = 1
    current_consecutive = 1

    # Reason: steps and dated events are one card each; a run of them is not a variety violation.
    def is_step(t: str) -> bool:
        return t.lower() in ('stepcard', 'timelineevent')

    for i in range(1, len(component_types)):
        if component_types[i] == component_types[i-1] and not is_step(component_types[i]):
            current_consecutive += 1
            max_consecutive = max(max_consecutive, current_consecutive)
        else:
            current_consecutive = 1

    # Validation checks
    meets_min_types = unique_count >= 4
    meets_no_consecutive = max_consecutive <= 2

    violations = []
    if not meets_min_types:
        violations.append(f'Only {unique_count} unique types, need at least 4')
    if not meets_no_consecutive:
        violations.append(f'Found {max_consecutive} consecutive same type, max allowed is 2')

    # Check for type dominance (no single type should be >40% of components)
    type_distribution = {t: component_types.count(t) for t in unique_types}
    meets_no_dominance = True
    if len(components) >= 5:
        for comp_type, count in type_distribution.items():
            ratio = count / len(components)
            if ratio > 0.40 and not is_step(comp_type):
                meets_no_dominance = False
                violations.append(
                    f"'{comp_type}' dominates at {count}/{len(components)} ({ratio:.0%}), max allowed is 40%"
                )

    return {
        'valid': meets_min_types and meets_no_consecutive and meets_no_dominance,
        'unique_types_count': unique_count,
        'max_consecutive_same_type': max_consecutive,
        'meets_min_types': meets_min_types,
        'meets_no_consecutive': meets_no_consecutive,
        'meets_no_dominance': meets_no_dominance,
        'violations': violations,
        'component_type_distribution': type_distribution
    }
