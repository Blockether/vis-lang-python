(ns vis-lang-python.extension
  (:require [vis-lang-python.core :as tools]))

(defn- format-code
  [opts]
  (tools/format-code opts))

(defn- lint-code
  [opts]
  (tools/lint-code opts))

(defn- run-tests
  [opts]
  (tools/run-tests opts))

(defn- repl-start
  [opts]
  (tools/repl-start opts))

(defn- repl-status
  [opts]
  (tools/repl-status opts))

(defn- repl-stop
  [opts]
  (tools/repl-stop opts))

(defn- repl-eval
  [code opts]
  (tools/repl-eval code opts))
