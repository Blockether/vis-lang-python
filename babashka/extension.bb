(ns vis-lang-python.extension
  (:require [vis-lang-python.core :as tools]))

(def vis-prompt
  "Use the Python tools instead of shell (signatures: (doc 'py/tool)):\n- Format -> (py/format-code {:source \"x=1\"})\n- Lint -> (py/lint-code {:paths [\"src\"]})\n- Test without a REPL -> (py/run-tests {:coverage true})\n- Start with project dependencies -> (py/repl-start {})\n- Find a live REPL -> (py/repl-status {})\n- Evaluate with project packages -> (py/repl-eval \"x + 1\" {}) after start\n- End the REPL -> (py/repl-stop {})")

(defn- ^:vis/async py--format-code
  [opts]
  (future
    (tools/format-code opts)))

(defn- ^:vis/async py--lint-code
  [opts]
  (future
    (tools/lint-code opts)))

(defn- ^:vis/async py--run-tests
  [opts]
  (future
    (tools/run-tests opts)))

(defn- ^:vis/async py--repl-start
  [opts]
  (future
    (tools/repl-start opts)))

(defn- ^:vis/async py--repl-status
  [opts]
  (future
    (tools/repl-status opts)))

(defn- ^:vis/async py--repl-stop
  [opts]
  (future
    (tools/repl-stop opts)))

(defn- ^:vis/async py--repl-eval
  [code opts]
  (future
    (tools/repl-eval code opts)))
