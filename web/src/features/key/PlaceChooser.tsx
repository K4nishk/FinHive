// The drives this PC has, plus a typed folder path: a browser cannot pick a folder on the server.
import { useState } from "react";
import type { KeyPlace } from "@/api/key";
import { Input } from "@/components/ui/input";
import { TEXT } from "./keyText";

const NOTES: Record<KeyPlace["kind"], string> = {
  removable: TEXT.removableNote,
  drive: TEXT.driveNote,
  network: TEXT.networkNote,
  pc: TEXT.pcNote,
};

function Option(props: {
  label: string;
  note?: string;
  detail?: string;
  checked?: boolean;
  disabled?: boolean;
  onChoose?: () => void;
}) {
  return (
    <label
      className="flex items-start gap-2 rounded-md border border-border p-2 text-sm aria-disabled:opacity-50"
      aria-disabled={props.disabled}
    >
      <input
        type="radio"
        name="key-place"
        className="mt-1"
        checked={props.checked ?? false}
        disabled={props.disabled}
        onChange={() => props.onChoose?.()}
      />
      <span className="grid">
        <span className="font-medium">{props.label}</span>
        {props.note ? <span className="text-muted-foreground">{props.note}</span> : null}
        {props.detail ? <span className="break-all text-muted-foreground">{props.detail}</span> : null}
      </span>
    </label>
  );
}

export function PlaceChooser(props: {
  legend: string;
  places: KeyPlace[];
  value: string;
  onChange: (folder: string) => void;
}) {
  const [typing, setTyping] = useState(false);
  return (
    <fieldset className="flex flex-col gap-2">
      <legend className="sr-only">{props.legend}</legend>
      {props.places.map((place) => (
        <Option
          key={place.folder}
          label={place.label}
          note={NOTES[place.kind]}
          detail={place.folder}
          checked={!typing && props.value === place.folder}
          onChoose={() => {
            setTyping(false);
            props.onChange(place.folder);
          }}
        />
      ))}
      <Option
        label={TEXT.otherFolder}
        checked={typing}
        onChoose={() => {
          setTyping(true);
          props.onChange("");
        }}
      />
      {typing ? (
        <label className="flex flex-col gap-1 text-sm">
          {TEXT.folderPath}
          <Input
            value={props.value}
            autoComplete="off"
            spellCheck={false}
            onChange={(e) => props.onChange(e.target.value)}
          />
        </label>
      ) : null}
      {!typing && props.places.some((p) => p.folder === props.value && !p.keeps_access_rules) ? (
        <p className="text-sm text-destructive">{TEXT.noAccessRules}</p>
      ) : null}
      <p role="note" className="text-sm text-muted-foreground">
        {TEXT.besideFinHive}
      </p>
      <Option label={TEXT.passwordManager} note={TEXT.passwordManagerNote} disabled />
      <Option label={TEXT.insideFinHive} note={TEXT.insideFinHiveNote} disabled />
    </fieldset>
  );
}
