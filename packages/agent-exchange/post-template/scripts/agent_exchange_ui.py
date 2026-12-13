"""HTML of the exchange pages and the fragments the page script polls: pages, styles and the JavaScript text.

Standard library only. Every text that comes from a project or a person goes through `html.escape`; the Markdown of a
question or todo is rendered by `agent_exchange_markdown`. The pages and the live JSON endpoints use the same entry
fragments, so a polled fragment is exactly what a reload would show.
"""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import agent_exchange_options as options
from agent_exchange_markdown import entry_parts, esc, inline, render_markdown

LOG = logging.getLogger("agent_exchange")

STYLE = ("body{font-family:sans-serif;max-width:60rem;margin:1rem auto;padding:0 1rem}"
         "pre{background:#f4f4f4;padding:.5rem;white-space:pre-wrap;word-break:break-word}"
         "textarea{width:100%;min-height:5rem}table{border-collapse:collapse}"
         "td,th{border:1px solid #ccc;padding:.3rem .6rem;text-align:left}"
         ".entry{border-top:1px solid #ccc;margin-top:1rem;padding-top:.5rem}"
         ".badge{display:inline-block;background:#e8e8e8;border-radius:.7rem;padding:0 .6rem;margin-right:.3rem;"
         "font-size:.85rem}.badge.wait{background:#fdf0d5;color:#8a5a00}"
         ".md blockquote{margin:.5rem 0 .5rem 1rem;padding-left:.8rem;border-left:3px solid #ccc;color:#444}"
         ".md code{background:#f4f4f4;padding:0 .2rem}.md pre code{padding:0}"
         ".status{min-height:1.2em;margin:.2rem 0;color:#555;font-size:.85rem}"
         ".gone-note{background:#fff3cd;padding:.3rem .5rem;margin:.3rem 0}"
         ".banner{background:#b00020;color:#fff;padding:.4rem .8rem;position:sticky;top:0}"
         "fieldset{margin:.6rem 0}.opt{margin:.15rem 0}.js-only{display:none}.js .js-only{display:inline-block}"
         ".js .save{display:none}[hidden]{display:none!important}")

APP_JS = r"""(function () {
  'use strict';
  var POLL_MS = 5000;
  var SAVE_MS = 1000;
  var FETCH_MS = 10000;
  var endpoint = document.body.getAttribute('data-live');
  var banner = document.getElementById('live-banner');
  var states = new WeakMap();
  var polling = false;
  var tick = 0;
  document.documentElement.classList.add('js');

  function stateOf(el) {
    var st = states.get(el);
    if (!st) {
      st = {dirty: false, seq: 0, timer: null, saving: 0, gone: false, savedAt: 0};
      states.set(el, st);
    }
    return st;
  }

  function request(url, options) {
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, FETCH_MS);
    options.signal = controller.signal;
    return fetch(url, options).then(function (response) {
      return response.json().catch(function () { return null; }).then(function (data) {
        return {ok: response.ok, status: response.status, data: data};
      });
    }).then(function (result) {
      clearTimeout(timer);
      return result;
    }, function (error) {
      clearTimeout(timer);
      throw error;
    });
  }

  function entryOf(node) {
    var el = node && node.closest ? node.closest('[data-key]') : null;
    return el && el.querySelector('form') ? el : null;
  }

  function hasFocus(el) {
    return el.contains(document.activeElement);
  }

  function isBusy(el) {
    var st = stateOf(el);
    return hasFocus(el) || st.dirty || st.saving > 0 || st.timer !== null;
  }

  function setStatus(el, text) {
    var status = el.querySelector('.status');
    if (status) { status.textContent = text; }
  }

  function isAnswered(form) {
    if (form.querySelector('input[name^="pick-"]:checked')) { return true; }
    var answer = form.querySelector('textarea[name="answer"]');
    if (answer) { return answer.value.trim() !== ''; }
    var done = form.querySelector('input[name="done"]');
    var note = form.querySelector('textarea[name="note"]');
    return Boolean(done && done.checked) || Boolean(note && note.value.trim() !== '');
  }

  function updateState(el, answered, version) {
    var badge = el.querySelector('[data-role="state"]');
    if (!answered) {
      if (badge) { badge.remove(); }
      return;
    }
    if (!badge) {
      badge = document.createElement('span');
      badge.className = 'badge wait';
      badge.setAttribute('data-role', 'state');
      var meta = el.querySelector('.meta');
      if (meta) { meta.appendChild(badge); }
    }
    badge.textContent = 'waiting for the project (version ' + version + ')';
  }

  function touch(el) {
    var st = stateOf(el);
    st.dirty = true;
    st.seq += 1;
    return st;
  }

  function schedule(el) {
    var st = touch(el);
    if (st.timer !== null) { clearTimeout(st.timer); }
    st.timer = setTimeout(function () {
      st.timer = null;
      save(el);
    }, SAVE_MS);
  }

  function save(el) {
    var st = stateOf(el);
    if (st.timer !== null) {
      clearTimeout(st.timer);
      st.timer = null;
    }
    if (!st.dirty || st.saving > 0) { return; }
    var form = el.querySelector('form');
    var seq = st.seq;
    st.saving += 1;
    setStatus(el, 'saving…');
    var finish = function (ok, message, data) {
      st.saving -= 1;
      st.savedAt = ++tick;
      if (ok) {
        if (st.seq === seq) { st.dirty = false; }
        updateState(el, isAnswered(form), data.version);
        setStatus(el, 'saved');
      } else {
        setStatus(el, 'not saved: ' + message);
      }
      if (st.dirty && st.seq !== seq) { save(el); }
    };
    request(form.getAttribute('action'), {
      method: 'POST',
      body: new URLSearchParams(new FormData(form)),
      headers: {'Accept': 'application/json'},
      credentials: 'same-origin',
      cache: 'no-store'
    }).then(function (result) {
      if (result.data && result.data.ok) {
        finish(true, '', result.data);
      } else {
        finish(false, result.data && result.data.error ? result.data.error : 'HTTP ' + result.status, null);
      }
    }, function () {
      finish(false, 'server not reachable', null);
    });
  }

  document.addEventListener('input', function (event) {
    var target = event.target;
    if (!target || target.type === 'checkbox' || target.type === 'radio') { return; }
    var el = entryOf(target);
    if (el) { schedule(el); }
  });

  document.addEventListener('change', function (event) {
    var target = event.target;
    if (!target || (target.type !== 'checkbox' && target.type !== 'radio')) { return; }
    var el = entryOf(target);
    if (el) {
      touch(el);
      save(el);
    }
  });

  document.addEventListener('click', function (event) {
    var button = event.target && event.target.closest ? event.target.closest('button[data-action]') : null;
    var el = entryOf(button);
    if (!button || !el) { return; }
    var action = button.getAttribute('data-action');
    var boxes = [];
    if (action === 'clear') {
      boxes = Array.prototype.slice.call(button.closest('fieldset').querySelectorAll('input'));
      boxes.forEach(function (box) { box.checked = false; });
    } else if (action === 'recommend') {
      Array.prototype.forEach.call(el.querySelectorAll('fieldset'), function (set) {
        if (!set.querySelector('input[data-recommended]')) { return; }
        Array.prototype.forEach.call(set.querySelectorAll('input'), function (box) {
          box.checked = box.hasAttribute('data-recommended');
        });
      });
    } else {
      return;
    }
    touch(el);
    save(el);
  });

  document.addEventListener('focusout', function (event) {
    var el = entryOf(event.target);
    if (!el || (event.relatedTarget && el.contains(event.relatedTarget))) { return; }
    if (stateOf(el).dirty) { save(el); }
  });

  document.addEventListener('submit', function (event) {
    var el = entryOf(event.target);
    if (el) {
      event.preventDefault();
      touch(el);
      save(el);
    }
  });

  function fromHtml(text) {
    var template = document.createElement('template');
    template.innerHTML = text;
    return template.content.firstElementChild;
  }

  function dropOrMark(el) {
    var st = stateOf(el);
    if (!isBusy(el) || (st.gone && !hasFocus(el) && st.saving === 0)) {
      el.remove();
      return;
    }
    if (!st.gone) {
      st.gone = true;
      var note = document.createElement('p');
      note.className = 'gone-note';
      note.textContent = 'taken over by the project or removed; this text was not saved';
      el.insertBefore(note, el.firstChild);
    }
  }

  function markBack(el) {
    var note = el.querySelector('.gone-note');
    if (note) { note.remove(); }
    stateOf(el).gone = false;
  }

  function apply(entries, startedAt) {
    var byKind = {};
    entries.forEach(function (entry) {
      var kind = entry.key.split(':')[0];
      (byKind[kind] = byKind[kind] || []).push(entry);
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-list]'), function (box) {
      var kind = box.getAttribute('data-list');
      var wanted = byKind[kind] || [];
      var keep = {};
      var existing = {};
      wanted.forEach(function (entry) { keep[entry.key] = true; });
      Array.prototype.slice.call(box.children).forEach(function (el) {
        var key = el.getAttribute('data-key');
        if (keep[key]) {
          existing[key] = el;
          if (stateOf(el).gone) { markBack(el); }
        } else {
          dropOrMark(el);
        }
      });
      var previous = null;
      wanted.forEach(function (entry) {
        var el = existing[entry.key];
        if (!el) {
          el = fromHtml(entry.html);
          box.insertBefore(el, previous ? previous.nextSibling : box.firstChild);
        } else {
          if (el.getAttribute('data-rev') !== entry.rev && !isBusy(el) && stateOf(el).savedAt < startedAt) {
            var fresh = fromHtml(entry.html);
            box.replaceChild(fresh, el);
            el = fresh;
          }
          if (el.previousElementSibling !== previous && !isBusy(el)) {
            box.insertBefore(el, previous ? previous.nextSibling : box.firstChild);
          }
        }
        previous = el;
      });
      var hint = document.querySelector('[data-empty-for="' + kind + '"]');
      if (hint) { hint.hidden = box.children.length > 0; }
    });
  }

  function setBanner(show) {
    if (banner) { banner.hidden = !show; }
  }

  function poll() {
    if (document.visibilityState === 'hidden' || polling) { return; }
    polling = true;
    var startedAt = ++tick;
    request(endpoint, {headers: {'Accept': 'application/json'}, credentials: 'same-origin', cache: 'no-store'})
      .then(function (result) {
        if (!result.ok || !result.data) { throw new Error('HTTP ' + result.status); }
        apply(result.data.entries, startedAt);
        setBanner(false);
      })
      .catch(function () { setBanner(true); })
      .then(function () { polling = false; });
  }

  if (endpoint) {
    setInterval(poll, POLL_MS);
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'visible') { poll(); }
    });
  }
})();
"""


def page(title: str, body: str, live: Optional[str] = None) -> bytes:
    """A whole page; `live` is the path of the JSON endpoint the script polls."""
    menu = '<p><a href="/">Projects</a> | <a href="/messages">Messages</a></p>'
    live_attr = f' data-live="{esc(live)}"' if live else ""
    doc = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{esc(title)}</title>'
           f'<style>{STYLE}</style><script src="/app.js" defer></script></head><body{live_attr}>'
           f'<div id="live-banner" class="banner" hidden>server not reachable</div>'
           f"{menu}<h1>{esc(title)}</h1>{body}</body></html>")
    return doc.encode("utf-8")


def _rev(*parts: Any) -> str:
    """A short fingerprint of what an entry fragment shows; it changes whenever one of the parts changes."""
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:12]


def _list_html(kind: str, entries: List[Dict[str, str]], empty: str, tag: str = "div") -> str:
    """The container of one kind of entries plus its hint for 'nothing here'."""
    hidden = " hidden" if entries else ""
    return (f'<{tag} data-list="{kind}">{"".join(e["html"] for e in entries)}</{tag}>'
            f'<p data-empty-for="{kind}"{hidden}>{esc(empty)}</p>')


def _kind_entries(entries: List[Dict[str, str]], kind: str) -> List[Dict[str, str]]:
    return [e for e in entries if e["key"].startswith(kind + ":")]


# ---------------------------------------------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------------------------------------------

def index_entries(rows: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    out = []
    for r in rows:
        rev = _rev(r["name"], r["last_seen"], r["activity"], r["open_questions"], r["open_todos"],
                   r["answers_waiting"], r["unread_messages"])
        key = f'project:{r["id"]}'
        link = f'/p/{urllib.parse.quote(r["id"])}'
        out.append({"key": key, "rev": rev, "html": (
            f'<tr data-key="{esc(key)}" data-rev="{rev}"><td><a href="{esc(link)}">{esc(r["name"])}</a> '
            f'({esc(r["id"])})</td><td>{r["open_questions"]}</td><td>{r["open_todos"]}</td>'
            f'<td>{r["answers_waiting"]}</td><td>{r["unread_messages"]}</td>'
            f'<td>{esc(r["last_seen"] or "never")}</td><td>{esc(r["activity"])}</td></tr>')})
    return out


def render_index(rows: List[Dict[str, Any]]) -> bytes:
    entries = index_entries(rows)
    table = ("<table><thead><tr><th>Project</th><th>Open questions</th><th>Open todos</th><th>Answers waiting</th>"
             "<th>Unread messages</th><th>Last seen</th><th>Activity</th></tr></thead>"
             + _list_html("project", entries, "No project has called yet. A project registers itself on its first "
                          "MCP request.", "tbody").replace("</tbody>", "</tbody></table>", 1))
    return page("Projects", table, "/live/projects")


# ---------------------------------------------------------------------------------------------------------------
# Questions and todos of one project
# ---------------------------------------------------------------------------------------------------------------

@functools.lru_cache(maxsize=128)
def _text_parts(markdown: str, entry_id: str) -> Tuple[str, Optional[str], str]:
    return entry_parts(markdown, entry_id)


@functools.lru_cache(maxsize=128)
def _detect(markdown: str, entry_id: str) -> Optional[options.Detection]:
    """The options of a question text, or None when it has none or the detection failed (then the page shows the
    question as plain text with one free-text field, as it always did)."""
    try:
        found = options.detect(markdown)
    except Exception as exc:  # noqa: BLE001 - a detection fault must never break the page; it is logged
        LOG.warning("option detection failed for entry %s: %s", entry_id, type(exc).__name__)
        return None
    return found if found.groups else None


def entry_rev(entry: Dict[str, Any]) -> str:
    # the selection a form shows is a function of the question text and the answer, both of which are in here
    return _rev(entry["id"], entry["kind"], entry["markdown"], entry["answer"], bool(entry["done"]), entry["note"],
                entry["version"], entry["answered_at"] is not None)


def _group_html(index: int, group: options.Group, picked: Tuple[str, ...]) -> str:
    kind = "checkbox" if group.multiple else "radio"
    legend = inline(group.label) if group.label else esc("Options" + (f" {group.key}" if group.key else ""))
    rows = []
    for option in group.options:
        checked = " checked" if option.letter in picked else ""
        mark = " data-recommended=\"1\"" if option.recommended else ""
        badge = ' <span class="badge">Recommended</span>' if option.recommended else ""
        rows.append(f'<div class="opt"><label><input type="{kind}" name="pick-{index}" value="{esc(option.letter)}"'
                    f'{checked}{mark}> {inline(option.label)}{badge}</label></div>')
    return (f'<fieldset><legend>{legend}</legend>{"".join(rows)}'
            f'<button type="button" class="js-only" data-action="clear">Clear</button></fieldset>')


def _options_form(detection: options.Detection, entry: Dict[str, Any]) -> Tuple[str, str]:
    """(HTML of the question text with its option groups, the value of the free-text field)."""
    selection = options.read_back(detection.groups, entry["answer"])
    html: List[str] = []
    index = 0
    for part in detection.parts:
        if isinstance(part, options.TextPart):
            if part.markdown.strip():
                html.append(render_markdown(part.markdown))
        else:
            html.append(_group_html(index, part.group, selection.picks.get(index, ())))
            index += 1
    return "".join(html), selection.free_text


def render_entry(project_id: str, entry: Dict[str, Any]) -> str:
    kind, entry_id = entry["kind"], entry["id"]
    shown_id, created, text = _text_parts(entry["markdown"], entry_id)
    detection = _detect(entry["markdown"], entry_id) if kind == "question" else None
    badges = [f'<span class="badge">{esc(shown_id)}</span>']
    if created:
        badges.append(f'<span class="badge">{esc(created)}</span>')
    if entry["answered_at"] is not None:
        badges.append(f'<span class="badge wait" data-role="state">waiting for the project '
                      f'(version {entry["version"]})</span>')
    head = ""
    if detection is not None:
        action = "answer"
        text, free = _options_form(detection, entry)
        head = f'<input type="hidden" name="options" value="{detection.fingerprint}">'
        if any(o.recommended for g in detection.groups for o in g.options):
            head += ('<p><button type="button" class="js-only" data-action="recommend">'
                     'Apply recommendations</button></p>')
        fields = f'<textarea name="answer" aria-label="Note (optional)">{esc(free)}</textarea>'
    elif kind == "question":
        action = "answer"
        fields = f'<textarea name="answer" aria-label="Answer">{esc(entry["answer"])}</textarea>'
    else:
        action = "todo"
        checked = " checked" if entry["done"] else ""
        fields = (f'<p><label><input type="checkbox" name="done" value="1"{checked}> done</label></p>'
                  f'<textarea name="note" aria-label="Note">{esc(entry["note"])}</textarea>')
    text_html = f'<div class="md">{text}</div>'
    form_open = f'<form method="post" action="/p/{esc(urllib.parse.quote(project_id))}/{action}">'
    form_rest = (f'<input type="hidden" name="id" value="{esc(entry_id)}">{head}{fields}'
                 f'<p class="save"><button>Save</button></p></form>')
    # with option groups the text is part of the form, since the groups sit between its paragraphs
    body = form_open + text_html + form_rest if detection is not None else text_html + form_open + form_rest
    return (f'<div class="entry" data-key="{esc(kind)}:{esc(entry_id)}" data-rev="{entry_rev(entry)}">'
            f'<div class="meta">{"".join(badges)}</div>{body}<p class="status" aria-live="polite"></p></div>')


def project_entries(view: Dict[str, Any]) -> List[Dict[str, str]]:
    """Questions first, then todos, each as {key, rev, html}, in the order the page shows them."""
    return [{"key": f'{e["kind"]}:{e["id"]}', "rev": entry_rev(e), "html": render_entry(view["id"], e)}
            for e in view["questions"] + view["todos"]]


def render_project(view: Dict[str, Any]) -> bytes:
    pid = view["id"]
    entries = project_entries(view)
    body = (f'<p>Last seen: {esc(view["last_seen"] or "never")}. Activity: {esc(view["activity"] or "-")}</p>'
            f'<h2>Questions</h2>{_list_html("question", _kind_entries(entries, "question"), "No open question.")}'
            f'<h2>Todos</h2>{_list_html("todo", _kind_entries(entries, "todo"), "No open todo.")}')
    return page(f'{view["name"]} ({pid})', body, f"/live/p/{urllib.parse.quote(pid)}")


# ---------------------------------------------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------------------------------------------

def message_entries(messages: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    out = []
    for m in messages:
        rev = _rev(m["id"], m["read_at"])
        key = f'message:{m["id"]}'
        state = "read" if m["read_at"] else "unread"
        out.append({"key": key, "rev": rev, "html": (
            f'<div class="entry" data-key="{esc(key)}" data-rev="{rev}"><strong>{esc(m["subject"])}</strong> '
            f'from {esc(m["from_project"])} to {esc(m["to_project"])}, {esc(m["sent_at"])}, {state}'
            f'<pre>{esc(m["body"])}</pre></div>')})
    return out


def render_messages(messages: List[Dict[str, Any]]) -> bytes:
    body = ("<p>The latest messages between projects (read only).</p>"
            + _list_html("message", message_entries(messages), "No messages yet."))
    return page("Messages", body, "/live/messages")
