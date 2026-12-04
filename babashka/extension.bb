(ns vis-lang-python.extension
  (:require [vis-lang-python.core :as tools]))

(def vis-prompt
  "Use the Python tools instead of shell (signatures: (doc 'py/tool)):\n- Format -> (py/format-code {:source \"x=1\"})\n- Lint -> (py/lint-code {:paths [\"src\"]})\n- Test without a REPL -> (py/run-tests {:coverage true})\n- Start with project dependencies -> (py/repl-start {})\n- Find a live REPL -> (py/repl-status {})\n- Evaluate with project packages -> (py/repl-eval \"x + 1\" {}) after start\n- End the REPL -> (py/repl-stop {})")

(defn- py--format-code
  [opts]
  (tools/format-code opts))

(defn- py--lint-code
  [opts]
  (tools/lint-code opts))

(defn- py--run-tests
  [opts]
  (tools/run-tests opts))

(defn- py--repl-start
  [opts]
  (tools/repl-start opts))

(defn- py--repl-status
  [opts]
  (tools/repl-status opts))

(defn- py--repl-stop
  [opts]
  (tools/repl-stop opts))

(defn- py--repl-eval
  [code opts]
  (tools/repl-eval code opts))
