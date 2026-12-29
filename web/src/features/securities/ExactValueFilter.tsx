import type { IDoesFilterPassParams } from "ag-grid-community";
import { useGridFilter, type CustomFilterProps } from "ag-grid-react";
import { useCallback, useMemo, useState } from "react";
import { Input } from "@/components/ui/input";
import type { Security } from "@/api/types";
import { distinctKeys, monthsByYear, passesExactFilter, type ExactFilterModel, type FilterKind } from "./filterLogic";

export interface ExactFilterParams {
  kind?: FilterKind;
}

const MONTH = new Intl.DateTimeFormat("en-IN", { month: "short" });
const label = (key: string, kind: FilterKind) =>
  key === "" ? "(Blank)" : kind === "month" ? MONTH.format(new Date(`${key}-01T00:00:00`)) : key;

/** The desktop's column filter (decision Q29): exact values, or months grouped by year. */
export function ExactValueFilter(props: CustomFilterProps<Security, unknown, ExactFilterModel> & ExactFilterParams) {
  const { model, onModelChange, getValue, api } = props;
  const kind: FilterKind = props.kind ?? "exact";
  const names = ["borrower_name", "depositor_name"].includes(props.colDef?.field ?? "");
  const [search, setSearch] = useState("");
  const [opened, setOpened] = useState(0);

  const doesFilterPass = useCallback(
    ({ node }: IDoesFilterPassParams<Security>) => passesExactFilter(model, getValue(node), kind),
    [model, getValue, kind],
  );
  // Re-read the column's values each time the popup opens: edits change them.
  useGridFilter({ doesFilterPass, afterGuiAttached: () => setOpened((n) => n + 1) });

  const keys = useMemo(() => {
    const values: unknown[] = [];
    api.forEachNode((node) => values.push(getValue(node)));
    return distinctKeys(values, kind);
    // `opened` is a deliberate dependency: it refreshes the list when the popup opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, getValue, kind, opened]);

  const visible = keys.filter((key) => label(key, kind).toLowerCase().includes(search.toLowerCase()));
  const selected = new Set(model ?? keys);
  const commit = (next: Set<string>) => onModelChange(next.size === keys.length ? null : [...next]);
  const toggle = (group: string[], on: boolean) => {
    const next = new Set(selected);
    for (const key of group) {
      if (on) next.add(key);
      else next.delete(key);
    }
    commit(next);
  };

  const row = (key: string, indent = false) => (
    <label key={key} className={`flex items-center gap-2 py-0.5 ${indent ? "pl-5" : ""}`}>
      <input type="checkbox" checked={selected.has(key)} onChange={(e) => toggle([key], e.target.checked)} />
      <span className={`truncate ${names ? "person-name" : ""}`}>{label(key, kind)}</span>
    </label>
  );

  return (
    <div className="flex w-64 flex-col gap-2 p-3 text-sm">
      <Input placeholder="Search values" value={search} onChange={(e) => setSearch(e.target.value)} />
      <label className="flex items-center gap-2 border-b border-border pb-2">
        <input
          type="checkbox"
          checked={selected.size === keys.length}
          onChange={(e) => commit(e.target.checked ? new Set(keys) : new Set())}
        />
        <span>Select all</span>
      </label>
      <div className="max-h-64 overflow-y-auto">
        {kind === "month"
          ? [...monthsByYear(visible).entries()].map(([year, months]) => (
              <div key={year || "blank"}>
                <label className="flex items-center gap-2 py-0.5 font-medium">
                  <input
                    type="checkbox"
                    checked={months.every((m) => selected.has(m))}
                    onChange={(e) => toggle(months, e.target.checked)}
                  />
                  <span>{year || "(Blank)"}</span>
                </label>
                {year ? months.map((m) => row(m, true)) : null}
              </div>
            ))
          : visible.map((key) => row(key))}
      </div>
      <button className="self-end text-xs text-muted-foreground hover:underline" onClick={() => onModelChange(null)}>
        Clear filter
      </button>
    </div>
  );
}
