import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown, RefreshCw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Input } from '../../../../components/ui';
import type { ModelInputMode } from './modelAdapters';

type ModelMenuPosition = {
  left: number;
  width: number;
  maxHeight: number;
  top?: number;
  bottom?: number;
};

export function ModelNameField({
  id,
  value,
  mode,
  allowCustomValue = false,
  options,
  disabled,
  invalid,
  fetchStatus,
  fetchStatusTone = 'neutral',
  fetching,
  showRefresh,
  fetchDisabled,
  emptyText,
  onOpen,
  onFetch,
  onChange,
  onBlur,
}: {
  id: string;
  value: string;
  mode: ModelInputMode;
  allowCustomValue?: boolean;
  options: string[];
  disabled: boolean;
  invalid: boolean;
  fetchStatus: string;
  fetchStatusTone?: 'neutral' | 'warning' | 'error';
  fetching: boolean;
  /** In manual mode this also turns the options into suggestions for the typed model name. */
  showRefresh: boolean;
  fetchDisabled: boolean;
  emptyText: string;
  onOpen: () => void;
  onFetch: () => void;
  onChange: (value: string) => void;
  onBlur: () => void;
}) {
  const { t } = useTranslation();
  // A manual field commits what is typed as it is typed. With showRefresh it also offers
  // fetched models as suggestions, which replace the text only when one is chosen.
  const manual = mode === 'manual';
  const listboxId = useId();
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [rootNode, setRootNode] = useState<HTMLDivElement | null>(null);
  // The root is only mounted for the variants that can show a list, and a manual field gains
  // that ability after mount once its model list arrives. Track the node itself so the list
  // always renders into the modal dialog that owns the field.
  const attachRoot = useCallback((node: HTMLDivElement | null) => {
    rootRef.current = node;
    setRootNode(node);
  }, []);
  // The settings dialog is modal: a list rendered outside it sits behind the backdrop.
  const portalHost = rootNode?.closest('dialog') ?? document.body;
  const inputRef = useRef<HTMLInputElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const wasFetching = useRef(fetching);
  const queryEditVersion = useRef(0);
  const fetchStartEditVersion = useRef(0);
  const [open, setOpen] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const [query, setQuery] = useState(value);
  const [activeIndex, setActiveIndex] = useState(0);
  // A manual field commits its text as typed, so Enter only takes a suggestion after the
  // arrow keys moved the highlight to one. Enter on its own keeps what was typed.
  const suggestionReached = useRef(false);
  const [menuPosition, setMenuPosition] = useState<ModelMenuPosition | null>(null);

  const updateMenuPosition = useCallback(() => {
    const rect = inputRef.current?.getBoundingClientRect();
    if (!rect) return;
    const gap = 6;
    const viewportPadding = 16;
    const desiredHeight = 240;
    const dialogRect = rootRef.current?.closest('dialog')?.getBoundingClientRect();
    const topBoundary = Math.max(viewportPadding, dialogRect ? dialogRect.top + 8 : viewportPadding);
    const bottomBoundary = Math.min(
      window.innerHeight - viewportPadding,
      dialogRect ? dialogRect.bottom - 8 : window.innerHeight - viewportPadding,
    );
    const spaceBelow = Math.max(0, bottomBoundary - rect.bottom - gap);
    const spaceAbove = Math.max(0, rect.top - topBoundary - gap);
    const openBelow = spaceBelow >= Math.min(desiredHeight, spaceAbove);
    const availableHeight = openBelow ? spaceBelow : spaceAbove;
    const base = {
      left: Math.max(viewportPadding, Math.min(rect.left, window.innerWidth - rect.width - viewportPadding)),
      width: rect.width,
      maxHeight: Math.max(52, Math.min(desiredHeight, availableHeight)),
    };
    setMenuPosition(
      openBelow ? { ...base, top: rect.bottom + gap } : { ...base, bottom: window.innerHeight - rect.top + gap },
    );
  }, []);

  useEffect(() => {
    if (fetching && !wasFetching.current) fetchStartEditVersion.current = queryEditVersion.current;
    const refreshCompleted = wasFetching.current && !fetching;
    wasFetching.current = fetching;
    if (!refreshCompleted || queryEditVersion.current !== fetchStartEditVersion.current) return;
    setActiveIndex(Math.max(0, options.indexOf(value)));
    suggestionReached.current = false;
    if (manual) {
      // Typing already saved the user's text, so offer the full list to replace it and only
      // while the field is being used; an empty list has nothing to show.
      if (options.length === 0 || document.activeElement !== inputRef.current) return;
      setShowAll(true);
      updateMenuPosition();
      setOpen(true);
      return;
    }
    setQuery('');
    updateMenuPosition();
    setOpen(true);
  }, [fetching, manual, options, updateMenuPosition, value]);

  useEffect(() => setQuery(value), [value]);
  useEffect(() => {
    if (!disabled) return;
    setOpen(false);
    setQuery(value);
  }, [disabled, value]);
  useEffect(() => {
    if (!open) return undefined;
    updateMenuPosition();
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!rootRef.current?.contains(target) && !menuRef.current?.contains(target)) {
        setOpen(false);
        setQuery(value);
        // The manual input reports its own blur; the combo input only leaves through here.
        if (!manual) onBlur();
      }
    };
    const handleViewportChange = () => updateMenuPosition();
    document.addEventListener('pointerdown', handlePointerDown, true);
    window.addEventListener('resize', handleViewportChange);
    window.addEventListener('scroll', handleViewportChange, true);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown, true);
      window.removeEventListener('resize', handleViewportChange);
      window.removeEventListener('scroll', handleViewportChange, true);
    };
  }, [manual, onBlur, open, updateMenuPosition, value]);

  const filteredOptions = useMemo(() => {
    const normalized = query.trim().toLocaleLowerCase();
    if (manual) {
      return showAll || !normalized
        ? options
        : options.filter((option) => option.toLocaleLowerCase().includes(normalized));
    }
    const matches = normalized ? options.filter((option) => option.toLocaleLowerCase().includes(normalized)) : options;
    const customValue = query.trim();
    return allowCustomValue && customValue && !options.includes(customValue) ? [...matches, customValue] : matches;
  }, [allowCustomValue, manual, options, query, showAll]);

  const selectOption = (option: string) => {
    onChange(option);
    onBlur();
    setQuery(option);
    setOpen(false);
    inputRef.current?.focus();
  };

  const openMenu = (everything = false) => {
    if (disabled) return;
    onOpen();
    // A manual field never shows an empty list: there is nothing to pick before models arrive.
    if (manual && options.length === 0) return;
    setShowAll(everything);
    // Searching the combo list starts from an empty query; manual text is already the value.
    if (!manual) setQuery('');
    setActiveIndex(Math.max(0, options.indexOf(value)));
    suggestionReached.current = false;
    updateMenuPosition();
    setOpen(true);
  };

  const closeMenu = () => {
    setOpen(false);
    setQuery(value);
  };

  const toggleMenu = () => {
    if (open) {
      closeMenu();
      inputRef.current?.focus();
      return;
    }
    if (document.activeElement === inputRef.current) openMenu(manual);
    else inputRef.current?.focus();
  };

  if (manual && !showRefresh) {
    return (
      <div className="settings-model-name-field" data-testid="settings-model-name-field" data-variant="manual">
        <Input
          id={id}
          value={value}
          disabled={disabled}
          invalid={invalid}
          placeholder={t('settingsPanel.models.modelIdPlaceholder')}
          onChange={onChange}
          onBlur={onBlur}
          data-testid="settings-model-name-field-input"
          data-variant="manual"
        />
        {fetchStatus ? (
          <p className="settings-model-name-field__status" data-tone={fetchStatusTone} role="status" data-testid="settings-model-name-field-status" data-variant="manual">
            {fetchStatus}
          </p>
        ) : null}
      </div>
    );
  }

  return (
    <div ref={attachRoot} className="settings-model-name-field" data-testid="settings-model-name-field" data-variant={manual ? 'manual' : 'combo'}>
      <div className="settings-model-name-field__combo" data-has-refresh={showRefresh || undefined}>
        <input
          ref={inputRef}
          id={id}
          type={manual ? 'text' : 'search'}
          role="combobox"
          value={query}
          aria-expanded={open}
          aria-controls={listboxId}
          aria-autocomplete="list"
          aria-invalid={invalid || undefined}
          disabled={disabled}
          placeholder={t(allowCustomValue || manual ? 'settingsPanel.models.modelIdPlaceholder' : 'settingsPanel.models.searchModel')}
          data-testid="settings-model-name-field-input"
          data-variant={manual ? 'manual' : 'combo'}
          onFocus={() => openMenu(manual)}
          onBlur={manual ? onBlur : undefined}
          onChange={(event) => {
            queryEditVersion.current += 1;
            const nextQuery = event.target.value;
            setQuery(nextQuery);
            setActiveIndex(0);
            suggestionReached.current = false;
            if (manual) {
              onChange(nextQuery);
              // Suggestions narrow down what is being typed, so they no longer show everything.
              setShowAll(false);
              if (options.length > 0) setOpen(true);
              return;
            }
            setOpen(true);
          }}
          onKeyDown={(event) => {
            // An IME commits its composition with keys of its own; those are not list input.
            if (event.nativeEvent.isComposing) return;
            if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
              event.preventDefault();
              // A manual list narrowed to nothing by the typed text offers every model again.
              const narrowedToNothing = manual && open && filteredOptions.length === 0;
              if (!open || narrowedToNothing) openMenu(manual);
              // A manual list opens on every model; one that is already open shows the matches.
              const shown = open && !narrowedToNothing ? filteredOptions : options;
              if (shown.length > 0) {
                const direction = event.key === 'ArrowDown' ? 1 : -1;
                // Read before the updater: React runs it later, after the flag below is set.
                const firstMove = manual && !suggestionReached.current;
                setActiveIndex((current) => {
                  // The first arrow key settles the highlight where Enter picks, so the
                  // suggestion shown as active is the one that gets chosen.
                  const moved = firstMove ? current : current + direction;
                  return (moved + shown.length) % shown.length;
                });
                if (manual) suggestionReached.current = true;
              }
            } else if (
              event.key === 'Enter' &&
              open &&
              filteredOptions[activeIndex] &&
              (!manual || suggestionReached.current)
            ) {
              event.preventDefault();
              selectOption(filteredOptions[activeIndex]);
            } else if (event.key === 'Enter' && manual && open) {
              event.preventDefault();
              closeMenu();
            } else if (event.key === 'Escape') {
              event.preventDefault();
              closeMenu();
            }
          }}
        />
        {manual && options.length === 0 ? null : (
          <button
            type="button"
            className="settings-model-name-field__toggle"
            aria-label={t('settingsPanel.models.openModelList')}
            aria-expanded={open}
            disabled={disabled}
            data-testid="settings-model-name-field-toggle-btn"
            onMouseDown={(event) => event.preventDefault()}
            onClick={toggleMenu}
          >
            <ChevronDown aria-hidden />
          </button>
        )}
        {showRefresh ? (
          <button
            type="button"
            className="settings-model-name-field__refresh"
            aria-label={t('settingsPanel.models.fetchLatestModels')}
            title={t('settingsPanel.models.fetchLatestModels')}
            data-loading={fetching || undefined}
            disabled={fetchDisabled}
            data-testid="settings-model-name-field-refresh-btn"
            onMouseDown={(event) => event.preventDefault()}
            onClick={onFetch}
          >
            <RefreshCw aria-hidden />
          </button>
        ) : null}
        {open && menuPosition
          ? createPortal(
              <div
                ref={menuRef}
                id={listboxId}
                className="settings-model-name-field__menu"
                role="listbox"
                data-empty={filteredOptions.length === 0 || undefined}
                data-testid="settings-model-name-field-listbox"
                style={menuPosition}
              >
                {filteredOptions.length === 0 ? (
                  <p className="settings-model-name-field__empty" role="status" data-testid="settings-model-name-field-empty">
                    {options.length === 0 ? emptyText : t('settingsPanel.models.noModelResults')}
                  </p>
                ) : (
                  filteredOptions.map((option, index) => (
                    <button
                      type="button"
                      role="option"
                      aria-selected={option === value}
                      data-active={index === activeIndex || undefined}
                      key={option}
                      data-testid="settings-model-name-field-option"
                      data-variant={option}
                      onMouseDown={(event) => event.preventDefault()}
                      onMouseEnter={() => setActiveIndex(index)}
                      onClick={() => selectOption(option)}
                    >
                      <span>{option}</span>
                      {option === value ? <Check aria-hidden /> : null}
                    </button>
                  ))
                )}
              </div>,
              portalHost,
            )
          : null}
      </div>
      {fetchStatus ? (
        <p className="settings-model-name-field__status" data-tone={fetchStatusTone} role="status" data-testid="settings-model-name-field-status" data-variant={manual ? 'manual' : 'combo'}>
          {fetchStatus}
        </p>
      ) : null}
    </div>
  );
}
