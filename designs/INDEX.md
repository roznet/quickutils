# quickutils design docs

### jobq
Queue for heavy commands on a Mac: xcodebuild builds and tests, or any command, a few at a time in the background, each on its own simulator, with status, logs and cancel.
Key exports: `bin/jobq`
→ Full doc: jobq.md
