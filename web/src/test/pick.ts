import { fireEvent, screen } from "@testing-library/react";

/** Chooses a value in one of the app's own dropdowns (`components/ui/select`), as a person does. */
export function pick(label: string, value: string): void {
  fireEvent.keyDown(screen.getByLabelText(label), { key: "Enter" });
  const items = screen.getAllByRole("menuitemradio");
  const item = items.find((i) => i.dataset.value === value);
  if (!item) throw new Error(`${label} has no ${value}, only ${items.map((i) => i.dataset.value).join(", ")}`);
  fireEvent.click(item);
}
