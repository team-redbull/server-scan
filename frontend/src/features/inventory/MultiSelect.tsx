import { useEffect, useRef, useState } from "react";

/**
 * A filter dropdown that takes one value, several, or none (= all): a button
 * naming the filter and its choice, and a checklist under it. Replaces the single-value
 * `<select>`s so "Dell and HP, available" is one filter, not two views.
 */

export interface MultiSelectOption {
  value: string;
  label: string;
  /** Rows this option would add or keep under every other filter; omitted until the fleet loads. */
  count?: number | undefined;
}

interface MultiSelectProps {
  /** The button's DOM id, which the E2E specs open it by. */
  id: string;
  label: string;
  options: MultiSelectOption[];
  selected: string[];
  /** One option ticked or unticked. The caller applies it to the live URL, never to a
   * render-time list, so two quick clicks cannot lose the first. */
  onToggle: (value: string) => void;
  /** Back to "all". */
  onClear: () => void;
}

/** The button's text for the current choice. */
function summary(options: MultiSelectOption[], selected: string[]): string {
  const labels = selected.map(
    (value) => options.find((o) => o.value === value)?.label ?? value,
  );
  return labels.length <= 2 ? labels.join(", ") : `${labels.length} selected`;
}

export function MultiSelect({
  id,
  label,
  options,
  selected,
  onToggle,
  onClear,
}: MultiSelectProps) {
  const [open, setOpen] = useState(false);
  const [alignRight, setAlignRight] = useState(false);
  const active = selected.length > 0;
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const away = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    return () => {
      document.removeEventListener("mousedown", away);
    };
  }, [open]);

  return (
    <div
      ref={root}
      className="relative"
      onKeyDown={(event) => {
        if (event.key === "Escape" && open) {
          setOpen(false);
          button.current?.focus();
        }
      }}
    >
      <div
        className={`flex items-center rounded-md border text-xs font-medium text-[var(--text-primary)] ${active ? "border-[var(--color-status-info)] bg-[var(--surface-hover)]" : "border-[var(--border-subtle)] bg-[var(--surface-raised)] hover:border-[var(--border-strong)]"}`}
      >
        <button
          ref={button}
          id={id}
          type="button"
          aria-label={label}
          aria-haspopup="true"
          aria-expanded={open}
          onClick={(event) => {
            // The checklist is up to 22rem wide: open it leftwards near the window's right edge.
            setAlignRight(
              event.currentTarget.getBoundingClientRect().left >
                window.innerWidth - 360,
            );
            setOpen((o) => !o);
          }}
          className="flex items-center gap-1.5 px-2.5 py-1.5"
        >
          <span className="max-w-64 truncate">
            {active ? `${label}: ${summary(options, selected)}` : label}
          </span>
          {!active && (
            <span aria-hidden="true" className="text-[var(--text-muted)]">
              ▾
            </span>
          )}
        </button>
        {active && (
          <button
            type="button"
            aria-label={`Clear ${label} filter`}
            onClick={onClear}
            className="py-1.5 pr-2 pl-0.5 text-[var(--text-muted)] hover:text-[var(--text-primary)]"
          >
            ×
          </button>
        )}
      </div>
      {open && (
        <div
          role="group"
          aria-label={`${label} options`}
          className={`absolute top-full ${alignRight ? "right-0" : "left-0"} z-20 mt-1 max-h-72 w-max max-w-[22rem] min-w-full overflow-y-auto rounded-md border border-[var(--border-strong)] bg-[var(--surface-raised)] p-1 shadow-lg`}
        >
          {selected.length > 0 && (
            <button
              type="button"
              onClick={onClear}
              className="w-full rounded px-2 py-1 text-left text-xs text-[var(--color-status-info)] hover:bg-[var(--surface-hover)]"
            >
              Clear (show all)
            </button>
          )}
          {options.map((option) => (
            <label
              key={option.value}
              className="flex cursor-pointer items-center gap-2 rounded px-2 py-1 text-xs font-normal text-[var(--text-primary)] hover:bg-[var(--surface-hover)]"
            >
              <input
                type="checkbox"
                checked={selected.includes(option.value)}
                onChange={() => {
                  onToggle(option.value);
                }}
              />
              <span className="min-w-0 flex-1">{option.label}</span>{" "}
              {option.count !== undefined && (
                <span className="tabular shrink-0 text-[var(--text-muted)]">
                  {option.count}
                </span>
              )}
            </label>
          ))}
        </div>
      )}
    </div>
  );
}
