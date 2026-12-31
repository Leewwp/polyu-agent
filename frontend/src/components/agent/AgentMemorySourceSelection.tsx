import { useId, useMemo, useState, type KeyboardEvent } from "react";

import { contentLangOf, useFeedLang } from "@/components/feed/feedLang";
import type { HeldSource, MemoryTarget, SourceRange } from "@/services/agentMemoryForgetService";

const labels = {
  zh: {
    source: "你的原提问",
    instructions: "请在原提问中选取一段文字。键盘可用 Shift 加方向键。确认后仅将所选片段存入长期记忆。",
    selected: "所选片段",
    invalid: "请缩短所选文字，或重新选取一段含文字的完整片段。",
    confirm: "确认记住所选片段",
    replacementInstructions: "请在原提问中选取新内容。键盘可用 Shift 加左右方向键。",
    choose: "选择一条要替换的旧记忆",
    previous: "完整旧内容",
    next: "新片段",
    consequence: "确认后，所选旧条目的整条内容将替换为这个新片段。",
    replace: "确认替换整条旧记忆"
  },
  en: {
    source: "Your original question",
    instructions: "Select text in your original question. With a keyboard, use Shift and the arrow keys. Confirming saves only the selected passage in long-term memory.",
    selected: "Selected passage",
    invalid: "Shorten your selection or select a complete passage containing text.",
    confirm: "Remember the selected passage",
    replacementInstructions: "Select the new text from your original question. With a keyboard, use Shift and the left or right arrow key.",
    choose: "Choose one old memory to replace",
    previous: "Full old memory",
    next: "New passage",
    consequence: "Confirming replaces the entire selected memory entry with this new passage.",
    replace: "Replace the entire old memory"
  }
};

type Props = { source: HeldSource; buttonClass: string } & (
  | { onRemember: (range: SourceRange) => void; replacement?: never }
  | { onRemember?: never; replacement: { targets: MemoryTarget[]; onReplace: (target: MemoryTarget, range: SourceRange) => void } }
);

export function AgentMemorySourceSelection({ source, buttonClass, onRemember, replacement }: Props) {
  const { lang } = useFeedLang();
  const t = labels[lang];
  const sourceId = useId();
  const instructionsId = useId();
  const targetGroup = useId();
  const warningId = useId();
  const [targetId, setTargetId] = useState<string>();
  const target = replacement?.targets.find(({ id }) => id === targetId);
  const [selected, setSelected] = useState<SourceRange>();
  const contentLanguage = contentLangOf(source.content);
  const { value, offsets } = useMemo(() => {
    // Textareas expose LF-normalized coordinates. Map each visible boundary back to the original.
    const offsets = [0];
    for (let index = 0; index < source.content.length; index++) {
      if (source.content[index] === "\r" && source.content[index + 1] === "\n") index++;
      offsets.push(index + 1);
    }
    return { value: source.content.replace(/\r\n?/g, "\n"), offsets };
  }, [source.content]);

  function splitsPair(offset: number) {
    const before = source.content.charCodeAt(offset - 1);
    const after = source.content.charCodeAt(offset);
    return before >= 0xd800 && before <= 0xdbff && after >= 0xdc00 && after <= 0xdfff;
  }

  function captureSelection(textarea: HTMLTextAreaElement) {
    const { selectionStart, selectionEnd } = textarea;
    setSelected(selectionStart === selectionEnd
      ? undefined
      : { start: offsets[selectionStart], end: offsets[selectionEnd] });
  }

  function extendSelection(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (!event.shiftKey || event.altKey || event.metaKey || event.ctrlKey
      || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
    // Chromium may leave a readonly textarea's range untouched on Shift+Arrow.
    event.preventDefault();
    const textarea = event.currentTarget;
    const { selectionStart, selectionEnd, selectionDirection } = textarea;
    const backward = selectionDirection === "backward";
    const anchor = backward ? selectionEnd : selectionStart;
    const focus = backward ? selectionStart : selectionEnd;
    const step = event.key === "ArrowRight" ? 1 : -1;
    let next = Math.max(0, Math.min(value.length, focus + step));
    if (splitsPair(offsets[next])) next += step;
    textarea.setSelectionRange(Math.min(anchor, next), Math.max(anchor, next), next < anchor ? "backward" : "forward");
    captureSelection(textarea);
  }

  const passage = selected ? source.content.slice(selected.start, selected.end) : "";
  const valid = selected && passage.length <= 500 && passage.trim().length > 0
    && !splitsPair(selected.start) && !splitsPair(selected.end);

  return (
    <div className="mt-2 min-w-0 space-y-2">
      {replacement && (
        <fieldset className="min-w-0">
          <legend className="font-semibold">{t.choose}</legend>
          <ul className="max-h-[min(16dvh,10rem)] overflow-auto rounded-md border border-[var(--feed-line)]">
            {replacement.targets.map(({ id, content }) => (
              <li key={id} className="border-b border-[var(--feed-line)] last:border-0">
                <label className="flex cursor-pointer items-start gap-2 px-3 py-2">
                  <input
                    type="radio"
                    name={targetGroup}
                    className="mt-1 size-4 shrink-0 accent-[var(--polyu-red)]"
                    checked={targetId === id}
                    onChange={() => setTargetId(id)}
                  />
                  <span lang={contentLangOf(content)} className="whitespace-pre-wrap [overflow-wrap:anywhere]">{content}</span>
                </label>
              </li>
            ))}
          </ul>
        </fieldset>
      )}
      <div>
        <label htmlFor={sourceId} className="font-semibold">{t.source}</label>
        <p id={instructionsId} className="text-[var(--feed-text-secondary)]">{replacement ? t.replacementInstructions : t.instructions}</p>
      </div>
      <textarea
        id={sourceId}
        aria-describedby={instructionsId}
        lang={contentLanguage}
        readOnly
        value={value}
        rows={3}
        className="block max-h-[22dvh] w-full select-text resize-y rounded-md border border-[var(--feed-line)] bg-[var(--feed-card)] p-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--polyu-red)]"
        onKeyDown={extendSelection}
        onSelect={(event) => captureSelection(event.currentTarget)}
      />
      <div aria-live="polite" className={replacement ? "grid min-w-0 gap-2 sm:grid-cols-2" : undefined}>
        {target && (
          <div className="min-w-0 rounded-md border border-[var(--feed-line)] p-2">
            <p className="font-semibold">{t.previous}</p>
            <p lang={contentLangOf(target.content)} className="max-h-[11dvh] overflow-auto whitespace-pre-wrap [overflow-wrap:anywhere]">
              {target.content}
            </p>
          </div>
        )}
        {valid ? (
          <div className={replacement ? "min-w-0 rounded-md border border-[var(--feed-line)] p-2" : undefined}>
            <p className="font-semibold">{replacement ? t.next : t.selected}</p>
            <p lang={contentLanguage} className="max-h-[11dvh] overflow-auto whitespace-pre-wrap [overflow-wrap:anywhere]">{passage}</p>
          </div>
        ) : selected && <p>{t.invalid}</p>}
      </div>
      {replacement && <p id={warningId} className="text-[var(--feed-text-secondary)]">{t.consequence}</p>}
      <button
        className={buttonClass}
        type="button"
        aria-describedby={replacement ? warningId : undefined}
        disabled={!valid || Boolean(replacement && !target)}
        onClick={() => {
          if (!valid) return;
          if (replacement && target) replacement.onReplace(target, selected);
          else onRemember?.(selected);
        }}
      >
        {replacement ? t.replace : t.confirm}
      </button>
    </div>
  );
}
