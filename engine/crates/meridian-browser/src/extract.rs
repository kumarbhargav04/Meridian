//! Lean HTML-to-Markdown and structured extraction implemented in Rust.
//!
//! This is a deliberately small, dependency-free parser for low-RAM extraction of rendered
//! DOM HTML (e.g. for research pages): it strips scripts/styles/noscript/SVG, converts common
//! block and inline tags to Markdown, decodes basic HTML entities, and returns structured
//! metadata (title, meta description, headings, links, word/character counts). It is not a
//! full HTML5 parser and never executes scripts. Processing is streaming and output buffers
//! are bounded by `max_chars` so hostile or very large pages cannot force unbounded memory.

use serde::{Deserialize, Serialize};

/// Default maximum number of Markdown characters returned.
pub const DEFAULT_MAX_CHARS: usize = 200_000;
/// Hard upper bound for Markdown characters returned by the engine.
pub const HARD_MAX_CHARS: usize = 500_000;

const MAX_TITLE_CHARS: usize = 300;
const MAX_DESCRIPTION_CHARS: usize = 500;
const MAX_HEADINGS: usize = 200;
const MAX_LINKS: usize = 500;
const MAX_LINK_HREF_CHARS: usize = 500;
const MAX_LINK_TEXT_CHARS: usize = 200;
const MAX_ALT_CHARS: usize = 200;
const MAX_ENTITY_CHARS: usize = 12;

/// A heading found in the document.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Heading {
    pub level: u8,
    pub text: String,
}

/// A link found in the document.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Link {
    pub text: String,
    pub href: String,
}

/// Structured metadata extracted alongside Markdown.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct StructuredPage {
    pub title: Option<String>,
    pub description: Option<String>,
    pub headings: Vec<Heading>,
    pub links: Vec<Link>,
    pub text_length: usize,
    pub word_count: usize,
}

/// Result of a lean HTML extraction.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExtractedPage {
    pub markdown: String,
    pub structured: StructuredPage,
    /// Number of characters in the returned Markdown.
    pub length: usize,
    /// True when the Markdown (or underlying source) was cut at `max_chars`.
    pub truncated: bool,
}

#[derive(Debug, Clone)]
enum Token {
    Text(String),
    Start {
        name: String,
        attrs: Vec<(String, String)>,
        self_closing: bool,
    },
    End {
        name: String,
    },
}

fn is_void_tag(name: &str) -> bool {
    matches!(
        name,
        "area"
            | "base"
            | "br"
            | "col"
            | "embed"
            | "hr"
            | "img"
            | "input"
            | "link"
            | "meta"
            | "param"
            | "source"
            | "track"
            | "wbr"
    )
}

/// Decode a single HTML entity starting right after `&`. Bounded lookahead avoids O(n^2)
/// scans on hostile input with many unterminated `&` characters.
fn decode_entity_at(after: &str) -> Option<(char, usize)> {
    let mut semi = None;
    for (idx, ch) in after.char_indices().take(MAX_ENTITY_CHARS + 1) {
        if ch == ';' {
            semi = Some(idx);
            break;
        }
        if ch == '&' || ch == '<' || ch.is_whitespace() {
            break;
        }
    }
    let semi = semi?;
    if semi == 0 || semi > MAX_ENTITY_CHARS {
        return None;
    }
    let entity = &after[..semi];
    let value = match entity {
        "amp" => Some('&'),
        "lt" => Some('<'),
        "gt" => Some('>'),
        "quot" => Some('"'),
        "apos" => Some('\''),
        "nbsp" => Some(' '),
        _ if entity.starts_with("#x") || entity.starts_with("#X") => {
            u32::from_str_radix(&entity[2..], 16)
                .ok()
                .and_then(char::from_u32)
        }
        _ if entity.starts_with('#') => entity[1..].parse::<u32>().ok().and_then(char::from_u32),
        _ => None,
    };
    value.map(|ch| (ch, semi + 1))
}

fn decode_entities(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut rest = input;
    while let Some(amp) = rest.find('&') {
        out.push_str(&rest[..amp]);
        let after = &rest[amp + 1..];
        if let Some((ch, consumed)) = decode_entity_at(after) {
            out.push(ch);
            rest = &after[consumed..];
        } else {
            out.push('&');
            rest = after;
        }
    }
    out.push_str(rest);
    out
}

fn parse_attrs(input: &str) -> Vec<(String, String)> {
    let mut attrs = Vec::new();
    let mut rest = input.trim_start();
    loop {
        rest = rest.trim_start();
        if rest.is_empty() || rest.starts_with('/') || rest.starts_with('>') {
            break;
        }
        let name_end = rest
            .find(|c: char| c.is_whitespace() || c == '=' || c == '/' || c == '>')
            .unwrap_or(rest.len());
        if name_end == 0 {
            // Skip an unexpected character to guarantee progress.
            let mut chars = rest.chars();
            chars.next();
            rest = chars.as_str();
            continue;
        }
        let name = rest[..name_end].to_ascii_lowercase();
        rest = rest[name_end..].trim_start();
        let mut value = String::new();
        if let Some(after_eq) = rest.strip_prefix('=') {
            let after_eq = after_eq.trim_start();
            if let Some(quote) = after_eq.chars().next().filter(|c| *c == '"' || *c == '\'') {
                let body = &after_eq[quote.len_utf8()..];
                if let Some(end) = body.find(quote) {
                    value = decode_entities(&body[..end]);
                    rest = &body[end + quote.len_utf8()..];
                } else {
                    value = decode_entities(body);
                    rest = "";
                }
            } else {
                let end = after_eq
                    .find(|c: char| c.is_whitespace() || c == '>')
                    .unwrap_or(after_eq.len());
                value = decode_entities(&after_eq[..end]);
                rest = &after_eq[end..];
            }
        }
        attrs.push((name, value));
    }
    attrs
}

fn attr<'a>(attrs: &'a [(String, String)], name: &str) -> Option<&'a str> {
    attrs
        .iter()
        .find(|(key, _)| key == name)
        .map(|(_, value)| value.as_str())
}

/// Non-allocating ASCII case-insensitive substring search.
fn find_case_insensitive(haystack: &str, needle: &str) -> Option<usize> {
    let hay = haystack.as_bytes();
    let needle = needle.as_bytes();
    if needle.is_empty() {
        return Some(0);
    }
    if needle.len() > hay.len() {
        return None;
    }
    for i in 0..=(hay.len() - needle.len()) {
        if hay[i..i + needle.len()]
            .iter()
            .zip(needle.iter())
            .all(|(a, b)| a.eq_ignore_ascii_case(b))
        {
            return Some(i);
        }
    }
    None
}

/// Stream tokens to `emit` without building a full token vector in memory.
fn scan_tokens<F: FnMut(Token)>(html: &str, mut emit: F) {
    let bytes = html.as_bytes();
    let mut i = 0usize;
    let mut text_start = 0usize;
    while i < bytes.len() {
        if bytes[i] != b'<' {
            i += 1;
            continue;
        }
        if i > text_start {
            emit(Token::Text(decode_entities(&html[text_start..i])));
        }
        let rest = &html[i..];
        if rest.starts_with("<!--") {
            i = rest
                .find("-->")
                .map(|end| i + end + 3)
                .unwrap_or(bytes.len());
            text_start = i;
            continue;
        }
        if rest.starts_with("<!") || rest.starts_with("<?") {
            i = rest.find('>').map(|end| i + end + 1).unwrap_or(bytes.len());
            text_start = i;
            continue;
        }
        // Find the closing '>' while respecting quoted attribute values.
        let mut j = i + 1;
        let mut quote: Option<u8> = None;
        while j < bytes.len() {
            let b = bytes[j];
            match quote {
                Some(q) if b == q => quote = None,
                Some(_) => {}
                None if b == b'"' || b == b'\'' => quote = Some(b),
                None if b == b'>' => break,
                None => {}
            }
            j += 1;
        }
        if j >= bytes.len() {
            // Unterminated tag: keep the remainder as text.
            emit(Token::Text(decode_entities(&html[i..])));
            i = bytes.len();
            text_start = i;
            break;
        }
        let inner = html[i + 1..j].trim();
        i = j + 1;
        text_start = i;
        if inner.is_empty() {
            continue;
        }
        if let Some(closing) = inner.strip_prefix('/') {
            let name = closing
                .trim()
                .split(|c: char| c.is_whitespace() || c == '>')
                .next()
                .unwrap_or("")
                .to_ascii_lowercase();
            if !name.is_empty() {
                emit(Token::End { name });
            }
            continue;
        }
        let inner_trimmed = inner.trim_end_matches('/').trim();
        let name_end = inner_trimmed
            .find(|c: char| c.is_whitespace())
            .unwrap_or(inner_trimmed.len());
        let name = inner_trimmed[..name_end].to_ascii_lowercase();
        if name.is_empty() {
            continue;
        }
        let attrs = parse_attrs(&inner_trimmed[name_end..]);
        // HTML only honors self-closing syntax for void/foreign elements; raw-text tags
        // such as `<script src=/x/>` must still consume content until their end tag.
        let raw_text_tag = matches!(name.as_str(), "script" | "style" | "noscript" | "template");
        let self_closing = if raw_text_tag || name == "title" {
            false
        } else if is_void_tag(&name) {
            true
        } else {
            inner.ends_with('/')
        };
        emit(Token::Start {
            name: name.clone(),
            attrs,
            self_closing,
        });
        if raw_text_tag {
            let close = format!("</{name}");
            if let Some(offset) = find_case_insensitive(&html[i..], &close) {
                // Jump to the closing tag; its content is intentionally dropped.
                i += offset;
                text_start = i;
            }
        } else if name == "title" {
            // Title is raw text in HTML: `<title>a < b</title>` must not parse `< b` as a tag.
            if let Some(offset) = find_case_insensitive(&html[i..], "</title") {
                if offset > 0 {
                    emit(Token::Text(decode_entities(&html[i..i + offset])));
                }
                i += offset;
                text_start = i;
            }
        }
    }
    if text_start < bytes.len() {
        emit(Token::Text(decode_entities(&html[text_start..])));
    }
}

fn truncate_chars(value: &str, max_chars: usize) -> String {
    value.chars().take(max_chars).collect()
}

fn is_block_tag(name: &str) -> bool {
    matches!(
        name,
        "p" | "div"
            | "section"
            | "article"
            | "header"
            | "footer"
            | "main"
            | "aside"
            | "nav"
            | "ul"
            | "ol"
            | "li"
            | "table"
            | "tr"
            | "td"
            | "th"
            | "blockquote"
            | "pre"
            | "figure"
            | "figcaption"
            | "form"
            | "fieldset"
            | "dl"
            | "dt"
            | "dd"
            | "address"
    )
}

fn heading_level(name: &str) -> Option<u8> {
    match name {
        "h1" => Some(1),
        "h2" => Some(2),
        "h3" => Some(3),
        "h4" => Some(4),
        "h5" => Some(5),
        "h6" => Some(6),
        _ => None,
    }
}

/// Returns true when `href` uses an allowed scheme (`http`, `https`, `mailto`) or is a
/// relative/protocol-relative URL. ASCII whitespace and control characters are ignored while
/// resolving the scheme so `java&#9;script:` cannot bypass the check.
fn is_safe_href(href: &str) -> bool {
    let trimmed = href.trim();
    if trimmed.is_empty() {
        return false;
    }
    let normalized: String = trimmed
        .chars()
        .filter(|ch| !ch.is_ascii_whitespace() && !ch.is_ascii_control())
        .collect();
    if normalized.is_empty() {
        return false;
    }
    let before_path = normalized
        .find(['/', '?', '#'])
        .map(|idx| &normalized[..idx])
        .unwrap_or(&normalized);
    match before_path.find(':') {
        None => true, // relative or protocol-relative URL
        Some(colon) => {
            let scheme = normalized[..colon].to_ascii_lowercase();
            matches!(scheme.as_str(), "http" | "https" | "mailto")
        }
    }
}

fn escape_link_url(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for ch in value.chars() {
        match ch {
            '(' => out.push_str("%28"),
            ')' => out.push_str("%29"),
            '<' => out.push_str("%3C"),
            '>' => out.push_str("%3E"),
            '\\' => out.push_str("%5C"),
            c if c.is_ascii_control() || c.is_ascii_whitespace() => out.push_str("%20"),
            c => out.push(c),
        }
    }
    out
}

struct Extractor {
    markdown: String,
    markdown_chars: usize,
    max_chars: usize,
    truncated: bool,
    plain: String,
    plain_chars: usize,
    title: Option<String>,
    title_buf: Option<String>,
    description: Option<String>,
    headings: Vec<Heading>,
    links: Vec<Link>,
    heading_buf: Option<(u8, String)>,
    link_stack: Vec<(String, String)>,
    pending_space: bool,
    at_line_start: bool,
}

impl Extractor {
    fn new(max_chars: usize) -> Self {
        Self {
            markdown: String::new(),
            markdown_chars: 0,
            max_chars,
            truncated: false,
            plain: String::new(),
            plain_chars: 0,
            title: None,
            title_buf: None,
            description: None,
            headings: Vec::new(),
            links: Vec::new(),
            heading_buf: None,
            link_stack: Vec::new(),
            pending_space: false,
            at_line_start: true,
        }
    }

    fn push_md_char(&mut self, ch: char, mark_truncated: bool) -> bool {
        if self.markdown_chars >= self.max_chars {
            if mark_truncated {
                self.truncated = true;
            }
            return false;
        }
        self.markdown.push(ch);
        self.markdown_chars += 1;
        true
    }

    fn push_md_str(&mut self, value: &str) {
        for ch in value.chars() {
            if !self.push_md_char(ch, true) {
                break;
            }
        }
    }

    fn pop_md_trailing_space(&mut self) {
        while self.markdown.ends_with(' ') || self.markdown.ends_with('\t') {
            if self.markdown.pop().is_some() {
                self.markdown_chars = self.markdown_chars.saturating_sub(1);
            }
        }
    }

    fn ensure_newline(&mut self) {
        self.pop_md_trailing_space();
        if !self.markdown.is_empty() && !self.markdown.ends_with('\n') {
            self.push_md_char('\n', false);
        }
        self.at_line_start = true;
        self.pending_space = false;
    }

    fn ensure_blank_line(&mut self) {
        self.ensure_newline();
        if !self.markdown.is_empty() && !self.markdown.ends_with("\n\n") {
            self.push_md_char('\n', false);
        }
        self.at_line_start = true;
        self.pending_space = false;
    }

    fn flush_pending_space(&mut self) {
        if self.pending_space && !self.at_line_start && self.push_md_char(' ', true) {
            if let Some((_, buf)) = self.link_stack.last_mut() {
                push_capped(buf, ' ', MAX_LINK_TEXT_CHARS * 2);
            }
        }
        self.pending_space = false;
    }

    fn push_inline(&mut self, text: &str) {
        let in_link = !self.link_stack.is_empty();
        for ch in text.chars() {
            if ch.is_whitespace() {
                if !self.at_line_start {
                    self.pending_space = true;
                }
                continue;
            }
            if self.pending_space {
                self.flush_pending_space();
            }
            if self.at_line_start {
                self.at_line_start = false;
            }
            if in_link
                && matches!(ch, '\\' | '[' | ']' | '*' | '_' | '`')
                && !self.push_md_char('\\', true)
            {
                break;
            }
            if !self.push_md_char(ch, true) {
                break;
            }
            if let Some((_, buf)) = self.link_stack.last_mut() {
                push_capped(buf, ch, MAX_LINK_TEXT_CHARS * 2);
            }
        }
    }

    fn push_plain(&mut self, text: &str) {
        for word in text.split_whitespace() {
            if self.plain_chars >= self.max_chars {
                break;
            }
            if !self.plain.is_empty() {
                if self.plain_chars >= self.max_chars {
                    break;
                }
                self.plain.push(' ');
                self.plain_chars += 1;
            }
            for ch in word.chars() {
                if self.plain_chars >= self.max_chars {
                    break;
                }
                self.plain.push(ch);
                self.plain_chars += 1;
            }
        }
    }

    fn push_raw(&mut self, value: &str) {
        self.flush_pending_space();
        if self.at_line_start && !value.is_empty() {
            self.at_line_start = false;
        }
        self.push_md_str(value);
    }

    fn on_start(&mut self, name: &str, attrs: &[(String, String)], self_closing: bool) {
        if name == "body" {
            self.finalize_title();
        }
        match name {
            "title" if !self_closing => self.title_buf = Some(String::new()),
            "meta" => {
                if attr(attrs, "name").is_some_and(|v| v.eq_ignore_ascii_case("description")) {
                    if let Some(content) = attr(attrs, "content") {
                        let cleaned = content.split_whitespace().collect::<Vec<_>>().join(" ");
                        if !cleaned.is_empty() {
                            self.description =
                                Some(truncate_chars(&cleaned, MAX_DESCRIPTION_CHARS));
                        }
                    }
                }
            }
            "img" => {
                if let Some(alt) = attr(attrs, "alt").map(str::trim).filter(|v| !v.is_empty()) {
                    let alt = truncate_chars(alt, MAX_ALT_CHARS);
                    self.push_inline(&format!("[image: {alt}]"));
                }
            }
            "br" => self.ensure_newline(),
            "hr" => {
                self.ensure_blank_line();
                self.push_raw("---");
                self.ensure_blank_line();
            }
            "li" => {
                self.ensure_newline();
                self.push_raw("- ");
                self.at_line_start = false;
            }
            "strong" | "b" if !self_closing => self.push_raw("**"),
            "em" | "i" if !self_closing => self.push_raw("*"),
            "code" if !self_closing => self.push_raw("`"),
            "a" if !self_closing => {
                let href = attr(attrs, "href").unwrap_or("").trim();
                if is_safe_href(href) {
                    let href = truncate_chars(href, MAX_LINK_HREF_CHARS);
                    self.push_raw("[");
                    self.link_stack.push((href, String::new()));
                } else {
                    self.link_stack.push((String::new(), String::new()));
                }
            }
            other => {
                if let Some(level) = heading_level(other) {
                    if !self_closing {
                        self.ensure_blank_line();
                        let hashes = "#".repeat(level as usize);
                        self.push_raw(&format!("{hashes} "));
                        self.heading_buf = Some((level, String::new()));
                    }
                } else if is_block_tag(other) && !self_closing {
                    self.ensure_newline();
                }
            }
        }
    }

    fn finalize_title(&mut self) {
        if let Some(buf) = self.title_buf.take() {
            let cleaned = buf.split_whitespace().collect::<Vec<_>>().join(" ");
            if !cleaned.is_empty() {
                self.title = Some(truncate_chars(&cleaned, MAX_TITLE_CHARS));
            }
        }
    }

    fn on_end(&mut self, name: &str) {
        match name {
            "title" => self.finalize_title(),
            "body" => {
                self.title_buf = None;
            }
            "a" => {
                if let Some((href, text)) = self.link_stack.pop() {
                    if !href.is_empty() {
                        self.push_raw(&format!("]({})", escape_link_url(&href)));
                        let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
                        if self.links.len() < MAX_LINKS {
                            let label = if text.is_empty() {
                                href.clone()
                            } else {
                                truncate_chars(&text, MAX_LINK_TEXT_CHARS)
                            };
                            self.links.push(Link { text: label, href });
                        }
                    }
                }
            }
            "strong" | "b" => self.push_raw("**"),
            "em" | "i" => self.push_raw("*"),
            "code" => self.push_raw("`"),
            other => {
                if let Some(level) = heading_level(other) {
                    if let Some((_, buf)) = self.heading_buf.take() {
                        let cleaned = buf.split_whitespace().collect::<Vec<_>>().join(" ");
                        if !cleaned.is_empty() {
                            let text = truncate_chars(&cleaned, MAX_TITLE_CHARS);
                            if self.headings.len() < MAX_HEADINGS {
                                self.headings.push(Heading { level, text });
                            }
                        }
                        self.ensure_blank_line();
                    }
                } else if is_block_tag(other) {
                    self.ensure_newline();
                }
            }
        }
    }

    fn on_text(&mut self, text: &str) {
        if let Some(buf) = self.title_buf.as_mut() {
            let current = buf.chars().count();
            if current <= MAX_TITLE_CHARS {
                let remaining = MAX_TITLE_CHARS + 1 - current;
                for ch in text.chars().take(remaining) {
                    buf.push(ch);
                }
            }
            return;
        }
        if let Some((_, buf)) = self.heading_buf.as_mut() {
            let current = buf.chars().count();
            if current <= MAX_TITLE_CHARS {
                let remaining = MAX_TITLE_CHARS + 1 - current;
                for ch in text.chars().take(remaining) {
                    buf.push(ch);
                }
            }
            self.push_inline(text);
            self.push_plain(text);
            return;
        }
        self.push_inline(text);
        self.push_plain(text);
    }

    fn normalize_markdown(&mut self) {
        // Trim trailing spaces on each line and collapse 3+ newlines to a blank line.
        let mut out = String::with_capacity(self.markdown.len());
        let mut blank_run = 0usize;
        for line in self.markdown.lines() {
            let line = line.trim_end();
            if line.is_empty() {
                blank_run += 1;
                if blank_run <= 1 && !out.is_empty() {
                    out.push('\n');
                }
                continue;
            }
            blank_run = 0;
            if !out.is_empty() && !out.ends_with('\n') {
                out.push('\n');
            }
            out.push_str(line);
            out.push('\n');
        }
        self.markdown = out.trim().to_string();
    }
}

fn push_capped(buf: &mut String, ch: char, max_chars: usize) {
    if buf.chars().count() < max_chars {
        buf.push(ch);
    }
}

/// Extract Markdown + structured metadata from rendered DOM HTML.
///
/// `max_chars` is clamped to [`HARD_MAX_CHARS`]; the returned Markdown is truncated to it.
pub fn extract_html(html: &str, max_chars: usize) -> ExtractedPage {
    let max_chars = max_chars.clamp(1, HARD_MAX_CHARS);
    let mut extractor = Extractor::new(max_chars);
    let mut skip_tag: Option<(String, usize)> = None;
    scan_tokens(html, |token| match token {
        Token::Start {
            name,
            attrs,
            self_closing,
        } => {
            if let Some((skip, depth)) = skip_tag.as_mut() {
                if *skip == name && !self_closing {
                    *depth += 1;
                }
                return;
            }
            if matches!(
                name.as_str(),
                "script" | "style" | "noscript" | "svg" | "template"
            ) && !self_closing
            {
                skip_tag = Some((name, 1));
                return;
            }
            extractor.on_start(&name, &attrs, self_closing);
        }
        Token::End { name } => {
            if let Some((skip, depth)) = skip_tag.as_mut() {
                if *skip == name {
                    *depth -= 1;
                    if *depth == 0 {
                        skip_tag = None;
                    }
                }
                return;
            }
            extractor.on_end(&name);
        }
        Token::Text(text) => {
            if skip_tag.is_none() {
                extractor.on_text(&text);
            }
        }
    });
    extractor.normalize_markdown();
    let length = extractor.markdown.chars().count();
    let word_count = extractor.plain.split_whitespace().count();
    let text_length = extractor.plain.chars().count();
    ExtractedPage {
        markdown: extractor.markdown,
        structured: StructuredPage {
            title: extractor.title,
            description: extractor.description,
            headings: extractor.headings,
            links: extractor.links,
            text_length,
            word_count,
        },
        length,
        truncated: extractor.truncated,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts_headings_paragraphs_links_and_strips_scripts() {
        let html = "<!doctype html><html><head><title> Meridian  Page </title>\
            <meta name=\"description\" content=\"A local fixture &amp; test\">\
            <style>body { color: red; }</style></head><body>\
            <h1>Hello &amp; welcome</h1>\
            <p>First paragraph with a <a href=\"/next?a=1&amp;b=2\">next page</a> link.</p>\
            <ul><li>One</li><li>Two</li></ul>\
            <script>window.secret = 'do not extract';</script>\
            <h2>Details</h2><p>More <strong>bold</strong> and <em>italic</em> text.</p>\
            <a href=\"javascript:alert(1)\">bad link</a>\
            </body></html>";
        let result = extract_html(html, DEFAULT_MAX_CHARS);
        assert!(result.markdown.contains("# Hello & welcome"));
        assert!(result.markdown.contains("## Details"));
        assert!(result.markdown.contains("[next page](/next?a=1&b=2)"));
        assert!(result.markdown.contains("- One"));
        assert!(result.markdown.contains("**bold**"));
        assert!(result.markdown.contains("*italic*"));
        assert!(result.markdown.contains("bad link"));
        assert!(!result.markdown.contains("javascript:"));
        assert!(!result.markdown.contains("window.secret"));
        assert!(!result.markdown.contains("color: red"));
        assert_eq!(result.structured.title.as_deref(), Some("Meridian Page"));
        assert_eq!(
            result.structured.description.as_deref(),
            Some("A local fixture & test")
        );
        assert_eq!(result.structured.headings.len(), 2);
        assert_eq!(result.structured.headings[0].level, 1);
        assert_eq!(result.structured.headings[1].text, "Details");
        assert_eq!(result.structured.links.len(), 1);
        assert_eq!(result.structured.links[0].text, "next page");
        assert_eq!(result.structured.links[0].href, "/next?a=1&b=2");
        assert!(result.structured.word_count > 5);
        assert!(result.structured.text_length > 10);
        assert!(!result.truncated);
        assert_eq!(result.length, result.markdown.chars().count());
    }

    #[test]
    fn decodes_entities_and_handles_unquoted_attributes() {
        let html =
            "<p title=hello data-x='1'>&lt;tag&gt; &#65; &#x42; &quot;q&quot; &nbsp; end</p>";
        let result = extract_html(html, DEFAULT_MAX_CHARS);
        assert!(result.markdown.contains("<tag> A B \"q\" end"));
        let html2 = "<a href=/plain>Plain</a>";
        let result2 = extract_html(html2, DEFAULT_MAX_CHARS);
        assert!(result2.markdown.contains("[Plain](/plain)"));
        assert_eq!(result2.structured.links[0].href, "/plain");
    }

    #[test]
    fn truncates_markdown_at_max_chars() {
        let html = "<p>abcdefghij</p><p>klmnopqrst</p>";
        let result = extract_html(html, 5);
        assert!(result.truncated);
        assert_eq!(result.length, 5);
        assert_eq!(result.markdown, "abcde");
        let full = extract_html(html, 0);
        assert_eq!(full.length, 1);
        assert!(full.truncated);
    }

    #[test]
    fn images_and_skipped_elements_do_not_leak_markup() {
        let html = "<body><img alt=\"Diagram\" src=\"/x.png\"><svg><text>hidden svg</text></svg>\
            <template><p>hidden template</p></template><noscript>enable js</noscript>\
            <p>Visible</p></body>";
        let result = extract_html(html, DEFAULT_MAX_CHARS);
        assert!(result.markdown.contains("[image: Diagram]"));
        assert!(result.markdown.contains("Visible"));
        assert!(!result.markdown.contains("hidden svg"));
        assert!(!result.markdown.contains("hidden template"));
        assert!(!result.markdown.contains("enable js"));
        assert!(!result.markdown.contains("<p>"));
    }

    #[test]
    fn rejects_obfuscated_dangerous_links_and_escapes_link_markdown() {
        let html = "<p><a href=\"java&#9;script:alert(1)\">tab</a> \
            <a href=\"&#x0a;data:text/html,x\">nl</a> \
            <a href=\"vbscript:msgbox(1)\">vb</a> \
            <a href=\"https://example.com/a(b)\">ok [bracket]</a></p>";
        let result = extract_html(html, DEFAULT_MAX_CHARS);
        assert!(!result.markdown.contains("javascript:"));
        assert!(!result.markdown.contains("data:"));
        assert!(!result.markdown.contains("vbscript:"));
        assert!(result.markdown.contains("tab"));
        assert!(result.markdown.contains("nl"));
        assert!(result.markdown.contains("ok \\[bracket\\]"));
        assert!(result.markdown.contains("(https://example.com/a%28b%29)"));
        assert_eq!(result.structured.links.len(), 1);
        assert_eq!(result.structured.links[0].href, "https://example.com/a(b)");
    }

    #[test]
    fn raw_text_tags_with_trailing_slash_do_not_leak_and_inline_spacing_is_kept() {
        let html = "<script src=/x/>SCRIPT_SECRET</script>\
            <style/>STYLE_SECRET</style>\
            <p>visit <a href=\"/x\">link</a> and More <strong>bold</strong></p>";
        let result = extract_html(html, DEFAULT_MAX_CHARS);
        assert!(!result.markdown.contains("SCRIPT_SECRET"));
        assert!(!result.markdown.contains("STYLE_SECRET"));
        assert!(result.markdown.contains("visit [link](/x)"));
        assert!(result.markdown.contains("More **bold**"));
    }

    #[test]
    fn parses_title_as_raw_text_and_separates_table_cells() {
        let html = "<html><head><title>a < b</title></head>\
            <body><table><tr><td>A</td><td>B</td></tr></table><p>after</p></body></html>";
        let result = extract_html(html, DEFAULT_MAX_CHARS);
        assert_eq!(result.structured.title.as_deref(), Some("a < b"));
        assert!(result.markdown.contains("A\nB"), "{}", result.markdown);
        assert!(result.markdown.contains("after"));
        let malformed = "<title>unclosed <body><p>visible</p></body>";
        let result = extract_html(malformed, DEFAULT_MAX_CHARS);
        assert!(result.markdown.contains("visible"));
    }

    #[test]
    fn unterminated_entities_are_bounded_and_preserved() {
        let html = "<p>a & b &amp; c &#xZZ; end</p>";
        let result = extract_html(html, DEFAULT_MAX_CHARS);
        assert!(result.markdown.contains("a & b & c &#xZZ; end"));
    }
}
