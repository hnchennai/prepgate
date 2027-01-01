# config/retention

`raw_file.yaml`: what Apply does with the raw input file, `keep` or `delete`, and `idle_limit_minutes`, how long the local server keeps an upload waiting for Apply (scenario 8). See the engine README, "Raw file retention" and "Run the local server".

Every `*.yaml` file here needs a top-level `version` key.
