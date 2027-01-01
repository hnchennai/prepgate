"use client";

import { CircleX, TriangleAlert } from "lucide-react";
import { unstable_rethrow } from "next/navigation";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { PendingButton } from "@/components/pending-button";
import { Button } from "@/components/ui/button";
import { START_COMMAND } from "@/lib/engine-status";
import { formatFileSize } from "@/lib/format";
import { sampleFields, SAMPLES, type Sample } from "@/lib/samples";
import {
  checkRunForm,
  fileRefusal,
  MAX_OUTCOME_COLUMN_CHARS,
  MAX_TEXT_CHARS,
  OUTCOME_MEANINGS,
  readRunForm,
  USE_CASES,
  type FieldErrors,
  type FieldName,
} from "@/lib/upload-rules";
import { uploadAndInspect, type UploadProblem } from "./actions";

const ACCEPT = ".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
const NOT_SENT = "The upload did not reach the web app. Nothing was stored. Reload the page and try again.";

/**
 * The upload form (D45, AC 1 to 3). It has no action and no submit button: the one button is the
 * shared PendingButton, so a double press makes one call (AC 26). Everything is checked here
 * first, so a refused file is never sent, and then again on the server before anything is written.
 *
 * Keyboard (N7): Tab moves through the fields in order. "Choose a file" opens the file picker.
 * Space ticks a box, and the arrow keys move between the samples. Enter in a field does nothing:
 * only "Upload and inspect" sends the form.
 */
export function UploadForm({ samples = [] }: { samples?: Sample[] }) {
  const formRef = useRef<HTMLFormElement>(null);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [problem, setProblem] = useState<Extract<UploadProblem, { kind: "refused" }> | { kind: "not_sent" } | null>(null);
  // The chosen file's size only is shown. Its name is never put on screen: it may hold a person's
  // name (S4). The file itself is kept for the post, and only there.
  const [fileSize, setFileSize] = useState<number | null>(null);
  const chosen = useRef<File | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  // D75: the chosen sample, and what it typed into the form, so a file of the person's own can take
  // that out again. What the person typed over it is theirs and stays.
  const [sample, setSample] = useState<Sample | null>(null);
  // Bumped when a check fails, so the first field to fix takes focus once the errors are on screen.
  const [focusRequest, setFocusRequest] = useState(0);

  useEffect(() => {
    if (focusRequest > 0) formRef.current?.querySelector<HTMLElement>("[aria-invalid='true']")?.focus();
  }, [focusRequest]);

  /** The form's text controls are the browser's own (uncontrolled), so they are set there. */
  function control(name: string): HTMLInputElement | HTMLSelectElement {
    return formRef.current!.elements.namedItem(name) as HTMLInputElement | HTMLSelectElement;
  }

  /**
   * Fills the form from a sample, or takes a sample out (null). What the person typed stays: a field
   * is filled when it is empty or still holds what the last sample put there.
   */
  function onSampleChange(next: Sample | null) {
    if (sample !== null) clearSample(sample);
    if (next !== null) {
      const fields = sampleFields(next);
      const fill = (name: string) => void (control(name).value = fields[name]!);
      for (const name of Object.keys(fields)) if (!name.startsWith("outcome_") && control(name).value === "") fill(name);
      // The column and its meaning go together, here as in clearSample.
      if (control("outcome_column").value === "" && control("outcome_meaning").value === "") for (const name of ["outcome_column", "outcome_meaning"]) fill(name);
      const boxes = [...formRef.current!.querySelectorAll<HTMLInputElement>("input[name='use_cases']")];
      if (!boxes.some((box) => box.checked)) for (const box of boxes) box.checked = true;
      // Not the person's to say here: a sample is synthetic.
      (control("synthetic") as HTMLInputElement).checked = true;
    }
    chosen.current = null;
    if (fileInput.current) fileInput.current.value = "";
    setFileSize(null);
    setSample(next);
    setProblem(null);
    setErrors({});
  }

  function clearSample(from: Sample) {
    const typed = sampleFields(from);
    for (const [name, value] of Object.entries(typed)) if (!name.startsWith("outcome_") && control(name).value === value) control(name).value = "";
    // The column and its meaning go together: half of the sample's outcome is never left behind.
    if (control("outcome_column").value === typed.outcome_column) for (const name of ["outcome_column", "outcome_meaning"]) control(name).value = "";
  }

  function onFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0] ?? null;
    if (file !== null && sample !== null) {
      clearSample(sample);
      setSample(null);
    }
    chosen.current = file;
    setFileSize(file?.size ?? null);
    setProblem(null);
    const refusal = file === null ? null : fileRefusal(file.size);
    setErrors((current) => ({ ...current, file: refusal ?? undefined }));
  }

  async function upload() {
    const form = formRef.current;
    if (!form) return;
    const data = new FormData(form);
    const file = chosen.current;
    if (file === null) data.delete("file");
    else data.set("file", file);
    if (sample === null) data.delete("sample");
    const found: FieldErrors = {};
    const checked = checkRunForm(readRunForm(data));
    if (!checked.ok) Object.assign(found, checked.errors);
    const refusal = data.has("sample") ? null : fileRefusal(file?.size ?? null);
    if (refusal !== null) found.file = refusal;
    setErrors(found);
    if (Object.keys(found).length > 0) {
      setFocusRequest((n) => n + 1);
      return;
    }
    let result: UploadProblem;
    try {
      result = await uploadAndInspect(data);
    } catch (error) {
      // A stored run ends in a redirect to its page, which Next.js throws: let it through.
      unstable_rethrow(error);
      setProblem({ kind: "not_sent" });
      return;
    }
    if (result.kind === "invalid") {
      setErrors(result.errors);
      setFocusRequest((n) => n + 1);
    } else setProblem(result);
  }

  return (
    <form ref={formRef} noValidate onSubmit={(event) => event.preventDefault()} className="grid max-w-[720px] gap-6 rounded-lg border border-rule bg-surface p-6" data-testid="upload-form">
      <Field name="file" label="File" plainLabel hint="CSV or XLSX. A workbook with more than one sheet asks which sheet to read." errors={errors}>
        {(props) => (
          <div className="grid justify-items-start gap-1.5">
            {/* S4: the browser prints a chosen file's name beside its own button. That input is
                hidden from sight and from the keyboard; this button opens it, and shows no name. */}
            <input ref={fileInput} type="file" name="file" accept={ACCEPT} onChange={onFileChange} tabIndex={-1} aria-hidden="true" className="sr-only" />
            <Button {...props} type="button" onClick={() => fileInput.current?.click()}>
              Choose a file
            </Button>
            <p className="text-caption text-ink-muted tabular-nums" data-testid="file-size">
              {sample !== null ? `Sample file chosen, ${formatFileSize(sample.size)}.` : fileSize === null ? "No file chosen." : `1 file chosen, ${formatFileSize(fileSize)}.`}
            </p>
          </div>
        )}
      </Field>

      {samples.length > 0 ? <Samples samples={samples} chosen={sample} onChoose={onSampleChange} /> : null}

      <TextField name="dataset_name" field="datasetName" label="Dataset name" hint="How this run is listed. For example: Retail loan book, October." max={MAX_TEXT_CHARS} errors={errors} />
      <div className="grid gap-6 min-[1024px]:grid-cols-2">
        <TextField name="source_system" field="sourceSystem" label="Source system" hint="Where the file came from. For example: LOS export." max={MAX_TEXT_CHARS} errors={errors} />
        <TextField name="owner" field="owner" label="Data owner" hint="The team or person who owns the data." max={MAX_TEXT_CHARS} errors={errors} />
      </div>

      <Field name="as_of" field="asOf" label="As-of date" hint="The date the data was true on. Ages and days past due count from it." errors={errors}>
        {(props) => <input {...props} type="date" name="as_of" className={INPUT + " max-w-[220px] tabular-nums"} />}
      </Field>

      <fieldset className="grid gap-2" aria-describedby={errors.useCases ? "use_cases-error" : "use_cases-hint"}>
        <legend className="font-medium">Use cases</legend>
        <p id="use_cases-hint" className="text-caption text-ink-muted">
          What this data is meant for. Each one gets its own readiness check.
        </p>
        <div className="flex flex-wrap gap-x-6 gap-y-2">
          {USE_CASES.map((useCase, i) => (
            <label key={useCase.id} className="flex items-center gap-2">
              <input
                type="checkbox"
                name="use_cases"
                value={useCase.id}
                defaultChecked
                aria-invalid={errors.useCases && i === 0 ? true : undefined}
                className="size-4 accent-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
              />
              {useCase.label}
            </label>
          ))}
        </div>
        <FieldError id="use_cases-error" message={errors.useCases} />
      </fieldset>

      <div className="grid gap-6 min-[1024px]:grid-cols-2">
        <TextField
          name="outcome_column"
          field="outcomeColumn"
          label="Outcome column (optional)"
          hint="The column that records what happened, as the file's header names it."
          max={MAX_OUTCOME_COLUMN_CHARS}
          errors={errors}
          mono
        />
        <Field name="outcome_meaning" field="outcomeMeaning" label="What the outcome records" hint="Needed only when an outcome column is named." errors={errors}>
          {(props) => (
            <select {...props} name="outcome_meaning" defaultValue="" className={INPUT + " max-w-[260px]"}>
              <option value="">No outcome column</option>
              {OUTCOME_MEANINGS.map((meaning) => (
                <option key={meaning.id} value={meaning.id}>
                  {meaning.label}
                </option>
              ))}
            </select>
          )}
        </Field>
      </div>

      <div className="grid gap-6 min-[1024px]:grid-cols-2">
        <TextField name="purpose" field="purpose" label="Purpose (optional)" hint="What the data is for. The evidence pack prints it." max={MAX_TEXT_CHARS} errors={errors} />
        <TextField name="retention" field="retention" label="Retention (optional)" hint="How long the owner keeps the data. For example: 7 years." max={MAX_TEXT_CHARS} errors={errors} />
      </div>

      <label className="flex items-start gap-2">
        <input
          type="checkbox"
          name="synthetic"
          value="yes"
          defaultChecked
          className="mt-0.5 size-4 accent-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        />
        <span className="grid gap-0.5">
          <span>This file is synthetic test data</span>
          <span className="text-caption text-ink-muted">Untick it for real data. The evidence pack says which.</span>
        </span>
      </label>

      {problem ? <Problem problem={problem} /> : null}

      <div className="flex flex-wrap items-center gap-3">
        <PendingButton action={upload} onStart={() => setProblem(null)} label="Upload and inspect" pendingLabel="Uploading…" variant="primary" />
        <p className="text-caption text-ink-muted">Inspect reads the file, finds PII, profiles each column and runs the checks.</p>
      </div>
    </form>
  );
}

/** The samples (D75). Radio buttons: choosing one only fills in the form, and sends nothing. "No sample" takes it out. */
function Samples({ samples, chosen, onChoose }: { samples: Sample[]; chosen: Sample | null; onChoose: (sample: Sample | null) => void }) {
  return (
    <fieldset className="grid gap-2" aria-describedby="sample-hint" data-testid="samples">
      <legend className="font-medium">Use a sample file</legend>
      <p id="sample-hint" className="text-caption text-ink-muted">
        {samples.length === 1 ? "It holds synthetic data. Choosing it" : "Each holds synthetic data. Choosing one"} fills in the fields that are empty, and you can change any field.
      </p>
      {samples.map((sample) => (
        <label key={sample.word} className="flex items-start gap-2">
          <input
            type="radio"
            name="sample"
            value={sample.word}
            checked={chosen?.word === sample.word}
            onChange={() => onChoose(sample)}
            className="mt-0.5 size-4 accent-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          />
          <span className="grid gap-0.5">
            <span>{SAMPLES[sample.word].label}</span>
            <span className="text-caption text-ink-muted">{SAMPLES[sample.word].line}</span>
          </span>
        </label>
      ))}
      <label className="flex items-start gap-2">
        <input
          type="radio"
          name="sample"
          value=""
          checked={chosen === null}
          onChange={() => onChoose(null)}
          className="mt-0.5 size-4 accent-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        />
        <span>No sample. I will choose a file of my own.</span>
      </label>
      <p role="status" className="text-caption text-ink-muted">
        {chosen ? "The form is filled in. Press Upload and inspect." : null}
      </p>
    </fieldset>
  );
}

const INPUT =
  "h-9 w-full rounded-md border border-field-border bg-surface px-3 text-body text-ink transition-colors duration-150 ease-out focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent aria-invalid:border-fail";

interface ControlProps {
  id: string;
  "aria-describedby": string;
  "aria-invalid": true | undefined;
}

function Field({
  name,
  field,
  label,
  plainLabel = false,
  hint,
  errors,
  children,
}: {
  name: string;
  field?: FieldName;
  label: string;
  /** For a button control: its own words name it, and the label is a heading over it. */
  plainLabel?: boolean;
  hint: string;
  errors: FieldErrors;
  children: (props: ControlProps) => ReactNode;
}) {
  const id = useId();
  const message = errors[field ?? (name as FieldName)];
  return (
    <div className="grid content-start gap-1.5">
      {plainLabel ? (
        <p className="font-medium">{label}</p>
      ) : (
        <label htmlFor={id} className="font-medium">
          {label}
        </label>
      )}
      <p id={`${id}-hint`} className="text-caption text-ink-muted">
        {hint}
      </p>
      {children({ id, "aria-describedby": message ? `${id}-error` : `${id}-hint`, "aria-invalid": message ? true : undefined })}
      <FieldError id={`${id}-error`} message={message} />
    </div>
  );
}

function TextField({ name, field, label, hint, max, errors, mono = false }: { name: string; field: FieldName; label: string; hint: string; max: number; errors: FieldErrors; mono?: boolean }) {
  return (
    <Field name={name} field={field} label={label} hint={hint} errors={errors}>
      {(props) => <input {...props} type="text" name={name} maxLength={max} autoComplete="off" spellCheck={false} className={INPUT + (mono ? " font-mono text-mono" : "")} />}
    </Field>
  );
}

function FieldError({ id, message }: { id: string; message: string | undefined }) {
  // Space is not kept for it: the message appears under its field and pushes the form down once.
  return message ? (
    <p id={id} className="flex items-center gap-1.5 text-caption text-fail">
      <CircleX aria-hidden="true" className="size-4 shrink-0" />
      {message}
    </p>
  ) : null;
}

function Problem({ problem }: { problem: Extract<UploadProblem, { kind: "refused" }> | { kind: "not_sent" } }) {
  const engineDown = problem.kind === "refused" && problem.reason === "engine_down";
  return (
    <section role="alert" className="grid justify-items-start gap-2 rounded-lg border border-fail bg-surface p-4" data-testid="upload-problem">
      <p className="flex items-start gap-2 font-medium text-fail">
        {engineDown ? <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" /> : <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />}
        {problem.kind === "not_sent" ? NOT_SENT : problem.message}
      </p>
      {engineDown ? (
        <p className="text-ink-muted">
          Start PrepGate again from its folder with <code className="font-mono text-mono text-ink">{START_COMMAND}</code>
        </p>
      ) : null}
    </section>
  );
}
