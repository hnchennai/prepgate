# config/pack

Settings of the evidence pack itself (slice 5c).

- `branding.yaml`: optional. The credit on the pack's cover. Without it the cover line is `PrepGate`. With it the line is `PrepGate by <credit>`.

```yaml
version: 1
credit: Asha Verma
```

The file is git-ignored (spec D41). Each person who runs the engine sets their own, or none. Nothing in this folder is committed with a person's name.

When the file is there it must be valid, or the run is refused with `CONFIG_VALUE_INVALID` and the log names the file, never the credit. It holds `version` and `credit` and no other key. `credit` is text, 1 to 80 characters once trimmed, with no control or format character and no line or paragraph separator, and none of the words the pack never prints.

Like every `*.yaml` file under `config/`, the engine records the file's version and SHA-256 in lineage and in the run manifest, and the pack's cover lists it with the config files of the run.
