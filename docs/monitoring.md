# Log file and metrics

Each finished connection produces one record. From it the proxy updates the counters behind `/metrics` and, with `LOG_FILE` set, appends one line to the file. A fault while writing is reported once on stdout and does not affect traffic. See [README](../README.md#log-file). For the metric names and a scrape job, see [Prometheus metrics](../README.md#prometheus-metrics). To turn both off, see [Monitoring on or off](../README.md#monitoring-on-or-off).

## References

- [Prometheus exposition formats](https://prometheus.io/docs/instrumenting/exposition_formats/): the text format of `/metrics`.
- [Prometheus metric and label naming](https://prometheus.io/docs/practices/naming/).
- [Prometheus configuration](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#scrape_config): the scrape job.
- [RFC 8259](https://www.rfc-editor.org/rfc/rfc8259.html), JSON, and [RFC 3339](https://www.rfc-editor.org/rfc/rfc3339.html), timestamps: the format of each log line and its `time` field.

Back to the [documentation index](README.md).
