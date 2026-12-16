# Errata

**Project Study Guide, "Range":** it says CockroachDB splits tables into ranges of about 64 MiB.
In v23.1, the version this project runs, the default maximum range size is 512 MiB. The tables
here are far smaller, so each one is most likely a single range.
