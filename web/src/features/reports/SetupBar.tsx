// The saved report setups (Q239), above the calculator's inputs. Choosing one fills every input, and the
// rates are on screen before anything is sent (Q115). The box names a setup only while the inputs are
// still that setup's: after a change it is empty again, so it never says one thing and sends another.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import { listSetups, removeSetup, saveSetup } from "@/api/reports";
import type { ReportList, ReportSetup, ReportSetupBody } from "@/api/types";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { rateToSend } from "@/lib/money";

export const setupsKey = ["report-setups"] as const;
type Inputs = Omit<ReportSetupBody, "name" | "replace">;
const MAX_NAME = 60;

const same = (setup: ReportSetup, inputs: Inputs): boolean =>
  setup.mode === inputs.mode &&
  rateToSend(setup.interest_rate) === inputs.interest_rate &&
  rateToSend(setup.commission_rate) === inputs.commission_rate &&
  setup.commission_per === inputs.commission_per &&
  setup.period === inputs.period &&
  setup.unit === inputs.unit &&
  setup.tds === inputs.tds;

const failed = (error: unknown, nothing: string): string =>
  error instanceof ApiError && error.code === "too_many_setups"
    ? "The list of setups is full. Delete one first."
    : `${nothing} Try again.`;

export function SetupBar(props: {
  list: ReportList;
  /** The inputs on screen, or null while one of them is not valid. */
  inputs: Inputs | null;
  onChoose: (setup: ReportSetup) => void;
}) {
  const client = useQueryClient();
  const { role } = useRole();
  const canSave = can(role, "report.write");
  const [chosenId, setChosenId] = useState<number | null>(null);
  const [name, setName] = useState<string | null>(null); // null: the name box is closed
  const { data, isError } = useQuery({ queryKey: setupsKey, queryFn: listSetups });
  const setups = (data ?? []).filter((s) => s.list_name === props.list);
  const chosen = setups.find((s) => s.setup_id === chosenId && props.inputs !== null && same(s, props.inputs));

  const wanted = (name ?? "").trim().replace(/\s+/g, " ");
  const taken = setups.some((s) => s.name.toLowerCase() === wanted.toLowerCase());

  const save = useMutation({
    mutationFn: (body: ReportSetupBody) => saveSetup(body),
    onSuccess: (setup) => {
      setChosenId(setup.setup_id);
      setName(null);
      toast.success("Setup saved.");
    },
    onError: (error) => {
      if (!(error instanceof ApiError && error.code === "setup_exists"))
        toast.error(failed(error, "The setup was not saved."));
    },
    onSettled: () => client.invalidateQueries({ queryKey: setupsKey }), // also shows a name saved elsewhere
  });
  const remove = useMutation({
    mutationFn: removeSetup,
    onSuccess: () => toast.success("Setup deleted. Reports made with it do not change."),
    onError: (error) => toast.error(failed(error, "The setup was not deleted.")),
    onSettled: () => client.invalidateQueries({ queryKey: setupsKey }),
  });

  function submit() {
    if (!props.inputs || !wanted || save.isPending) return;
    save.mutate({ ...props.inputs, name: wanted, replace: taken });
  }

  if (isError) return <p className="text-sm text-muted-foreground">The saved setups could not be loaded.</p>;
  if (!canSave && setups.length === 0) return null;
  return (
    <div className="flex flex-wrap items-end gap-2" role="group" aria-label="Saved setups">
      <label className="grid w-full gap-1 text-sm sm:w-64">
        <span className="text-muted-foreground">Saved setup</span>
        <Select
          label="Saved setup"
          value={chosen ? String(chosen.setup_id) : ""}
          onChange={(id) => {
            const setup = setups.find((s) => String(s.setup_id) === id);
            if (!setup) return;
            setChosenId(setup.setup_id);
            setName(null);
            props.onChoose(setup);
          }}
          options={[
            ["", setups.length === 0 ? "None saved yet" : "Choose a setup"],
            ...setups.map((s) => [String(s.setup_id), s.name] as const),
          ]}
        />
      </label>
      {!canSave ? null : name === null ? (
        <>
          {chosen ? (
            <Button variant="outline" disabled={remove.isPending} onClick={() => remove.mutate(chosen.setup_id)}>
              Delete setup
            </Button>
          ) : (
            <Button
              variant="outline"
              disabled={props.inputs === null}
              title={props.inputs === null ? "Enter the rates and the period first" : undefined}
              onClick={() => setName("")}
            >
              Save as setup
            </Button>
          )}
        </>
      ) : (
        <>
          <label className="grid w-full gap-1 text-sm sm:w-56">
            <span className="text-muted-foreground">Name of the setup</span>
            <Input
              autoFocus
              value={name}
              maxLength={MAX_NAME}
              placeholder="Quarterly, 12%"
              autoComplete="off"
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") submit();
              }}
            />
          </label>
          <Button disabled={!wanted || props.inputs === null || save.isPending} onClick={submit}>
            {taken ? "Replace setup" : "Save setup"}
          </Button>
          <Button variant="outline" onClick={() => setName(null)}>
            Cancel
          </Button>
          {taken ? (
            <p role="status" className="w-full text-sm text-muted-foreground">
              A setup with this name is already saved. Replace writes over it.
            </p>
          ) : null}
        </>
      )}
    </div>
  );
}
