import { useState, type KeyboardEvent } from 'react';
import { X } from 'lucide-react';

import { cn } from '@/lib/utils';

export interface ListEditorProps {
  items: readonly string[];
  onChange: (items: string[]) => void;
  /** Accessible name for the text box, e.g. "Add a keyword". */
  label: string;
  placeholder?: string;
  addLabel?: string;
  /** Shown when the list is empty. */
  emptyText?: string;
  /** Return a plain-words problem, or null when the value is fine. */
  validate?: (value: string) => string | null;
  /** Clean a value before it is checked and added (default: trim). */
  normalize?: (value: string) => string;
  disabled?: boolean;
  className?: string;
}

/** Othex UI: a chip list with add and remove. Duplicates are refused. */
export function ListEditor({
  items,
  onChange,
  label,
  placeholder,
  addLabel = 'Add',
  emptyText = 'Nothing added yet.',
  validate,
  normalize = (v) => v.trim(),
  disabled,
  className,
}: ListEditorProps) {
  const [draft, setDraft] = useState('');
  const [problem, setProblem] = useState<string | null>(null);

  const add = () => {
    const value = normalize(draft);
    if (!value) return;
    if (items.includes(value)) {
      setProblem(`"${value}" is already in the list.`);
      return;
    }
    const issue = validate?.(value) ?? null;
    if (issue) {
      setProblem(issue);
      return;
    }
    setProblem(null);
    setDraft('');
    onChange([...items, value]);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      add();
    }
  };

  return (
    <div className={cn('flex flex-col gap-2', className)}>
      {items.length === 0 ? (
        <p className="text-xs text-muted-foreground">{emptyText}</p>
      ) : (
        <ul className="flex flex-wrap gap-2" aria-label={`${label}: list`}>
          {items.map((item) => (
            <li
              key={item}
              className="inline-flex min-h-[44px] max-w-full items-center gap-1 rounded-[10px] bg-muted pl-3 text-sm text-foreground"
            >
              <span className="truncate">{item}</span>
              <button
                type="button"
                disabled={disabled}
                aria-label={`Remove ${item}`}
                onClick={() => onChange(items.filter((i) => i !== item))}
                className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-[10px] text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex gap-2">
        <input
          type="text"
          value={draft}
          disabled={disabled}
          aria-label={label}
          aria-invalid={problem ? true : undefined}
          placeholder={placeholder}
          onChange={(e) => {
            setDraft(e.target.value);
            if (problem) setProblem(null);
          }}
          onKeyDown={onKeyDown}
          className="min-h-[44px] min-w-0 flex-1 rounded-[10px] border border-transparent bg-card px-3 text-sm text-foreground placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
        />
        <button
          type="button"
          disabled={disabled || !normalize(draft)}
          onClick={add}
          className="min-h-[44px] shrink-0 rounded-[10px] bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
        >
          {addLabel}
        </button>
      </div>
      {problem ? (
        <p role="alert" className="text-xs text-muted-foreground">
          {problem}
        </p>
      ) : null}
    </div>
  );
}
