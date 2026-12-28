// People (Q215 to Q217, Q221): every borrower and depositor of both lists, once each, with the PAN
// masked. A bookkeeper may add a person or a first PAN (Q226) and show a PAN (Q237); the owner also
// imports, changes and removes. A shown PAN lives in this
// component's state only, never in the query cache, and hides itself after 30 seconds.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FileUp, Search, UserPlus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import { addPerson, listPanEvents, listPeople, previewPans, removePan, revealPan, savePan } from "@/api/people";
import type { PanImportPreview, Person } from "@/api/types";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button } from "@/components/ui/button";
import { ConfirmDialog, Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { formatWhen } from "@/lib/utils";
import { PanImport } from "./PanImport";
import { panErrorText } from "./panText";

export const SHOWN_FOR_MS = 30_000;
const peopleKey = ["people"] as const;
const LIST_NAME = { securities: "Securities", deposits: "Deposits" } as const;
/** Who did it, by the role they have now (never an email). */
const BY = {
  owner: "by the owner",
  bookkeeper: "by a bookkeeper",
  viewer: "by a viewer",
  none: "by a former member",
} as const;
const capital = (word: string) => word.charAt(0).toUpperCase() + word.slice(1);

export function PeopleTab() {
  const { role } = useRole();
  const owner = can(role, "pan.write");
  const adds = can(role, "pan.add");
  const shows = can(role, "pan.show");
  const [adding, setAdding] = useState(false);
  const client = useQueryClient();
  const people = useQuery({ queryKey: [...peopleKey, "list"], queryFn: listPeople });
  const events = useQuery({ queryKey: [...peopleKey, "events"], queryFn: listPanEvents, enabled: owner });
  const input = useRef<HTMLInputElement>(null);
  const [search, setSearch] = useState("");
  const [preview, setPreview] = useState<PanImportPreview | null>(null);
  const [shown, setShown] = useState<{ id: number; pan: string } | null>(null);
  const [editing, setEditing] = useState<Person | null>(null);
  const [removing, setRemoving] = useState<Person | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!shown) return;
    const timer = setTimeout(() => setShown(null), SHOWN_FOR_MS);
    return () => clearTimeout(timer);
  }, [shown]);

  const refresh = () => client.invalidateQueries({ queryKey: peopleKey });
  const wanted = search.trim().toLowerCase();
  const rows = (people.data ?? []).filter((p) => p.name.toLowerCase().includes(wanted));
  const missing = (people.data ?? []).filter((p) => p.person_id === null).length;

  async function choose(file: File | undefined) {
    if (input.current) input.current.value = "";
    if (!file) return;
    setBusy(true);
    try {
      setPreview(await previewPans(file, file.name));
    } catch (error) {
      toast.error(panErrorText(error));
    } finally {
      setBusy(false);
    }
  }

  async function show(person: Person) {
    try {
      setShown({ id: person.person_id!, pan: await revealPan(person.person_id!) });
    } catch (error) {
      toast.error(panErrorText(error));
    } finally {
      await refresh();
    }
  }

  async function remove(person: Person) {
    setRemoving(null);
    setShown(null);
    try {
      await removePan(person.person_id!, person.row_version!);
      toast.success("The PAN was removed.");
    } catch (error) {
      toast.error(panErrorText(error));
    } finally {
      await refresh();
    }
  }

  return (
    <section className="flex h-full min-h-0 flex-col gap-4 overflow-y-auto p-4">
      <div className="flex flex-wrap items-center gap-2">
        {adds ? (
          <Button onClick={() => setAdding(true)}>
            <UserPlus /> Add person
          </Button>
        ) : null}
        {owner ? (
          <>
            <Button disabled={busy || preview !== null} onClick={() => input.current?.click()}>
              <FileUp /> Import PANs
            </Button>
            <input
              ref={input}
              type="file"
              accept=".csv,.xlsx"
              className="hidden"
              aria-label="PAN file"
              onChange={(e) => void choose(e.target.files?.[0])}
            />
          </>
        ) : null}
        <p className="text-sm text-muted-foreground">
          {people.data ? `${people.data.length} people, ${missing} without a PAN.` : ""}{" "}
          {shows ? "Each time a PAN is shown, it is recorded." : "Only the owner and a bookkeeper can show a full PAN."}
        </p>
        <div className="relative ml-auto w-72">
          <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-muted-foreground" />
          <Input
            className="pl-8"
            placeholder="Search names"
            aria-label="Search names"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
      </div>

      {preview ? (
        <PanImport
          preview={preview}
          onDone={() => {
            setPreview(null);
            void refresh();
          }}
        />
      ) : null}

      {people.isError ? (
        <p role="alert" className="text-sm text-destructive">
          The people could not be loaded.
        </p>
      ) : people.isPending ? (
        <p className="text-sm text-muted-foreground">Loading people…</p>
      ) : (
        <div className="shrink-0 overflow-x-auto rounded-md border border-border">
          <table className="w-full min-w-[calc(56rem*var(--widest,1))] table-fixed text-left text-sm">
            <thead className="bg-muted text-xs text-muted-foreground">
              <tr>
                <th className="sticky left-0 bg-muted p-2 font-medium">Name</th>
                <th className="w-44 p-2 font-medium">Is a</th>
                <th className="w-44 p-2 font-medium">In</th>
                <th className="w-32 p-2 font-medium">PAN</th>
                {adds ? <th className="w-60 p-2" aria-label="Actions" /> : null}
              </tr>
            </thead>
            <tbody>
              {rows.map((p) => {
                const open = shown !== null && shown.id === p.person_id ? shown.pan : null;
                return (
                  <tr key={p.name.toLowerCase()} className="h-12 border-t border-border" data-person={p.name}>
                    <td className="person-name sticky left-0 break-words bg-background p-2">{p.name}</td>
                    <td className="p-2">{p.roles.map(capital).join(", ") || "-"}</td>
                    <td className="p-2">{p.lists.map((l) => LIST_NAME[l]).join(", ") || "Neither list"}</td>
                    <td className="p-2 tabular-nums">
                      {open ?? p.pan_masked ?? <span className="text-muted-foreground">Not added</span>}
                    </td>
                    {adds ? (
                      <td className="p-2">
                        <div className="flex justify-end gap-1">
                          {p.person_id === null ? (
                            <Button size="sm" variant="outline" onClick={() => setEditing(p)}>
                              Add
                            </Button>
                          ) : (
                            <>
                              {shows ? (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  aria-pressed={open !== null}
                                  onClick={() => (open ? setShown(null) : void show(p))}
                                >
                                  {open ? "Hide" : "Show"}
                                </Button>
                              ) : null}
                              {owner ? (
                                <>
                                  <Button size="sm" variant="outline" onClick={() => setEditing(p)}>
                                    Change
                                  </Button>
                                  <Button size="sm" variant="ghost" onClick={() => setRemoving(p)}>
                                    Remove
                                  </Button>
                                </>
                              ) : null}
                            </>
                          )}
                        </div>
                      </td>
                    ) : null}
                  </tr>
                );
              })}
            </tbody>
          </table>
          {rows.length === 0 ? <p className="p-3 text-sm text-muted-foreground">No names match.</p> : null}
        </div>
      )}

      {owner && events.data && events.data.length > 0 ? (
        <details className="text-sm">
          <summary className="cursor-pointer font-medium">PAN record</summary>
          <ul className="mt-2 flex flex-col gap-1 text-muted-foreground">
            {events.data.map((e, i) => (
              <li key={i}>
                {formatWhen(e.at)} · {capital(e.action)} {BY[e.by_role ?? "none"]} ·{" "}
                {e.name ? <span className="person-name">{e.name}</span> : "name not recorded (PAN removed)"}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {adding ? (
        <AddPersonDialog
          owner={owner}
          onClose={() => {
            setAdding(false);
            void refresh();
          }}
        />
      ) : null}
      {editing ? (
        <PanDialog
          key={editing.name}
          person={editing}
          owner={owner}
          onClose={() => {
            setEditing(null);
            setShown(null);
            void refresh();
          }}
        />
      ) : null}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => (open ? undefined : setRemoving(null))}
        title="Remove this PAN?"
        description={`The PAN of ${removing?.name ?? ""} is deleted. The securities and deposits do not change.`}
        confirmLabel="Remove"
        destructive
        onConfirm={() => removing && void remove(removing)}
      />
    </section>
  );
}

function PanDialog({ person, owner, onClose }: { person: Person; owner: boolean; onClose: () => void }) {
  const [pan, setPan] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [shared, setShared] = useState(false); // the server said somebody else has it
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    try {
      await savePan({ name: person.name, pan, row_version: person.row_version, allow_shared: shared });
      toast.success("The PAN was saved.");
      onClose();
    } catch (error) {
      setProblem(panErrorText(error));
      setShared(owner && error instanceof ApiError && error.code === "pan_used_by_other");
      if (error instanceof ApiError && error.code === "edit_conflict") {
        toast.error(panErrorText(error));
        onClose();
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => (open ? undefined : onClose())}
      title={person.person_id === null ? "Add a PAN" : "Change the PAN"}
      description={`${person.name}. The same PAN is used in both lists.`}
    >
      <form
        className="grid gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <label className="grid gap-1 text-sm">
          PAN
          <Input
            aria-label="PAN"
            autoComplete="off"
            spellCheck={false}
            maxLength={20}
            value={pan}
            onChange={(e) => {
              setPan(e.target.value.toUpperCase());
              setProblem(null);
              setShared(false);
            }}
          />
        </label>
        {problem ? (
          <p role="alert" className="text-sm text-destructive">
            {problem}
          </p>
        ) : null}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={busy || pan.trim() === ""}>
            {shared ? "Save anyway" : "Save"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

function AddPersonDialog({ owner, onClose }: { owner: boolean; onClose: () => void }) {
  const [name, setName] = useState("");
  const [pan, setPan] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [close, setClose] = useState(false); // warned about a close name; the next press adds anyway
  const [shared, setShared] = useState(false); // the owner may add a PAN that somebody else has
  const [busy, setBusy] = useState(false);

  const edited = () => {
    setProblem(null);
    setClose(false);
    setShared(false);
  };

  async function save() {
    setBusy(true);
    try {
      const added = await addPerson({ name, pan, accept_close: close, allow_shared: shared });
      if (added.close_name) {
        setClose(true);
        setProblem(`There is already a close name: "${added.close_name}". Add only if this is another person.`);
        return;
      }
      toast.success("The person was added.");
      onClose();
    } catch (error) {
      setProblem(panErrorText(error));
      setShared(owner && error instanceof ApiError && error.code === "pan_used_by_other");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => (open ? undefined : onClose())}
      title="Add a person"
      description="A name and a PAN."
    >
      <form
        className="grid gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <label className="grid gap-1 text-sm">
          Name
          <Input
            aria-label="Name"
            autoComplete="off"
            maxLength={200}
            value={name}
            onChange={(e) => {
              setName(e.target.value);
              edited();
            }}
          />
        </label>
        <label className="grid gap-1 text-sm">
          PAN
          <Input
            aria-label="PAN"
            autoComplete="off"
            spellCheck={false}
            maxLength={20}
            value={pan}
            onChange={(e) => {
              setPan(e.target.value.toUpperCase());
              edited();
            }}
          />
        </label>
        {problem ? (
          <p role="alert" className="text-sm text-destructive">
            {problem}
          </p>
        ) : null}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={busy || name.trim() === "" || pan.trim() === ""}>
            {shared ? "Save anyway" : close ? "Add anyway" : "Add"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
