(ns vis-lang-python.core-test
  (:require [babashka.fs :as fs]
            [babashka.process :as child]
            [cheshire.core :as json]
            [clojure.string :as str]
            [clojure.test :refer [deftest is use-fixtures]]
            [vis-lang-python.core :as tools]
            [vis.extension :as vis])
  (:import [java.util UUID]
           [java.util.concurrent TimeUnit]))

(defn- wire-result [data]
  (json/parse-string (json/generate-string data {:key-fn #(if (keyword? %) (str/replace (name %) "-" "_") %)})))

(defn- snapshot [{:keys [id command cwd log child]} seconds]
  (let [p ^Process (:proc child)
        done (.waitFor p (long (* seconds 1000)) TimeUnit/MILLISECONDS)]
    {"id" id "command" command "cwd" cwd "pid" (.pid p)
     "status" (if done "exited" "running") "out" (slurp (fs/file log))
     "exit" (when done (.exitValue p))}))

(defn- host-for [root scratch state shells events]
  (fn [op payload]
    (swap! events conj op)
    (case op
      :workspace-root (str root)
      :state-dir (str state)
      :temp-dir (str scratch)
      :config ({"python.environment" "project" "python.dependency_sync" "auto"} payload)
      :host-env nil
      :hook-env {"VIS_SESSION_TMPDIR" (str scratch)}
      :shell (let [[command {:keys [cwd env shell-id]}] payload
                   id (or shell-id (str (UUID/randomUUID)))
                   log (fs/create-temp-file {:dir (str scratch)})
                   _ (when (some-> (get @shells id) :child :proc (.isAlive))
                       (throw (ex-info "Cannot replace a live shell." {})))
                   p (child/process ["/bin/sh" "-c" command]
                                    {:dir cwd :extra-env env
                                     :out (fs/file log) :err :out})
                   row {:id id :command command :cwd cwd :log log :child p}]
               (swap! shells assoc id row)
               (snapshot row 0))
      :shell-attach (when-let [row (get @shells payload)] (snapshot row 0))
      :shell-wait (let [[id seconds] payload] (snapshot (get @shells id) seconds))
      :shell-cancel (when-let [p (get-in @shells [payload :child])]
                      (child/destroy-tree p) nil)
      (throw (ex-info (str "Unexpected SDK call " op) {})))))

(def ^:dynamic *state* nil)

(use-fixtures :once
  (fn [tests]
    (let [state (fs/create-temp-dir {:prefix "vis-lang-python-state-test-"})]
      (try
        (binding [*state* state] (tests))
        (finally (fs/delete-tree state))))))

(defn- in-project [f]
  (let [base (fs/create-temp-dir {:prefix "vis-lang-python-test-"})
        [root scratch] (mapv #(fs/create-dir (fs/path base %)) ["project" "scratch"])
        shells (atom {})
        events (atom [])]
    (try
      (binding [vis/*host-call* (host-for root scratch *state* shells events)]
        (f root events))
      (finally
        (doseq [{:keys [child]} (vals @shells)] (child/destroy-tree child))
        (fs/delete-tree base)))))

(deftest host-refusal-never-falls-back
  (in-project
   (fn [_ _]
     (let [real-host vis/*host-call*]
       (binding [vis/*host-call* (fn [op data]
                                   (if (= op :shell)
                                     (throw (ex-info "Jail refused the Python tool." {}))
                                     (real-host op data)))]
         (is (thrown-with-msg? Exception #"Jail refused"
                               (tools/run-tests {})))
         (is (thrown-with-msg? Exception #"Jail refused"
                               (tools/format-code {:source "x=1"}))))))))

(deftest shared-results
  (in-project
   (fn [_ events]
     (let [fixture (json/parse-string (slurp "../tests/fixtures/parity.json"))
           declaration (:vis/extension (load-file "extension.bb"))
           mapping (into {} (map (fn [{:keys [id fn]}] [(name id) fn])) (:tools declaration))]
       (doseq [{:strs [tool options result]} fixture]
         (is (= result (wire-result ((mapping tool) (update-keys options keyword)))) tool)))
     (is (some #{:shell} @events) "The tools use the jail broker."))))

(deftest ruff-files-and-errors
  (in-project
   (fn [root _]
     (let [path (fs/path root "thing.py")]
       (spit (str path) "import os\nx=1\n")
       (is (= [(str (fs/real-path path))]
              (get (tools/format-code {:paths "thing.py" :is-written true}) :changed)))
       (is (= "import os\n\nx = 1\n" (slurp (str path))))
       (is (true? (get (tools/lint-code {:paths ["thing.py"] :is-fixed true}) :is-clean)))
       (is (= "x = 1" (str/trim (slurp (str path)))))
       (is (thrown-with-msg? Exception #"no Python file" (tools/format-code {})))
       (is (thrown-with-msg? Exception #"ruff could not format" (tools/format-code {:source "x = ("})))
       (is (thrown-with-msg? Exception #"no Python file" (tools/lint-code {})))
       (is (thrown-with-msg? Exception #"is_fixed rewrites files"
                             (tools/lint-code {:source "import os" :is-fixed true})))))))

(deftest pytest-results-and-errors
  (in-project
   (fn [root _]
     ;; Provision a dedicated project interpreter, not the backend's interpreter.
     (let [uv (str (fs/which "uv"))
           venv (str (fs/path root ".venv"))]
       (child/check (child/process [uv "venv" "--python" "3.12" venv] {:dir (str root)}))
       (child/check (child/process [uv "pip" "install" "--python" (str venv "/bin/python")
                                    "pytest==8.4.2" "coverage==7.10.7"] {:dir (str root)}))
       (spit (str (fs/path root "calc.py")) "def one():\n    return 1\n")
       (spit (str (fs/path root "test_calc.py"))
             "from calc import one\n\ndef test_pass():\n    assert one() == 1\n\ndef test_fail():\n    assert one() == 2\n")
       (let [result (tools/run-tests {:keyword "test_pass" :coverage true})]
         (is (= {"total" 1 "passed" 1 "failed" 0 "is_passed" true}
                (select-keys result ["total" "passed" "failed" "is_passed"])))
         (is (= 2 (get-in result ["coverage" "files" 0 "covered"])))
         (is (fs/regular-file? (fs/path root "coverage.json"))))
       (let [result (tools/run-tests {:max-failures 1})]
         (is (= "test_fail" (get-in result ["failures" 0 "test"])))
         (is (= 1 (get result "failed"))))
       (is (thrown-with-msg? Exception #"max_failures must be 0 or more"
                             (tools/run-tests {:max-failures -1})))))))

(deftest shared-profile-reuses-one-uv-environment
  (in-project
   (fn [root _]
     (let [real-host vis/*host-call*
           one (fs/create-dir (fs/path root "one"))
           two (fs/create-dir (fs/path root "two"))
           shared (fs/path *state* "shared-python")
           launches (atom [])]
       (spit (str (fs/path one "requirements.txt")) "pytest==8.4.2\ncoverage==7.10.7\n")
       (spit (str (fs/path two "test_shared.py")) "def test_shared():\n    assert True\n")
       (spit (str (fs/path two "pyproject.toml"))
             "[project]\nname = 'shared-fixture'\nversion = '0.1.0'\nrequires-python = '>=3.12'\n")
       (child/check (child/process [(str (fs/which "uv")) "lock" "--offline"] {:dir (str two)}))
       (binding [vis/*host-call* (fn [op data]
                                   (when (= :shell op) (swap! launches conj data))
                                   (if (and (= :config op) (= "python.environment" data))
                                     "shared"
                                     (real-host op data)))]
         (let [start (tools/repl-start {:cwd (str one)})
               other (tools/repl-start {:cwd (str two)})
               command (get start "command")]
           (is (true? (get start "is_running")))
           (is (true? (get other "is_running")))
           (is (= command (get other "command")))
           (is (= (str (fs/path shared "bin/python")) (first command)))
           (is (= "'8.4.2'" (get (tools/repl-eval "__import__('pytest').__version__" {:cwd (str two)}) "value")))
           (let [report (tools/run-tests {:cwd (str two) :coverage true})]
             (is (= 1 (get report "passed")))
             (is (map? (get report "coverage"))))
           (is (not-any? fs/exists? [(fs/path one ".venv") (fs/path two ".venv")]))
           (let [provision (filter #(str/includes? (first %) " venv --clear") @launches)]
             (is (= 1 (count provision)))
             (is (some #{(str shared)} (:read-write (second (first provision))))))
           (is (some #(str/includes? (first %) " export --no-emit-project") @launches))
           (is (false? (get (tools/repl-stop {:cwd (str one)}) "is_running")))
           (is (false? (get (tools/repl-stop {:cwd (str two)}) "is_running")))))))))

(deftest shared-profile-needs-uv
  (in-project
   (fn [_ _]
     (let [real-host vis/*host-call*
           real-which fs/which]
       (binding [vis/*host-call* (fn [op data]
                                   (if (and (= :config op) (= "python.environment" data))
                                     "shared"
                                     (real-host op data)))]
         (with-redefs [fs/which (fn [name] (when-not (= name "uv") (real-which name)))]
           (is (thrown-with-msg? Exception #"Install uv on PATH" (tools/run-tests {})))))))))

(deftest project-profile-and-hook-variables
  (in-project
   (fn [_ _]
     (let [real-host vis/*host-call*
           value (atom "one")]
       (binding [vis/*host-call* (fn [op data]
                                   (case op
                                     :hook-env {"PORT_TEST_ENV" @value}
                                     :config (if (= "python.dependency_sync" data) "never" (real-host op data))
                                     (real-host op data)))]
         (is (thrown-with-msg? Exception #"upgrade=True is not allowed"
                               (tools/repl-start {:upgrade true})))
         (is (true? (get (tools/repl-start {}) "is_running")))
         (is (= "'one'" (get (tools/repl-eval "__import__('os').environ['PORT_TEST_ENV']" {}) "value")))
         (reset! value "two")
         (is (thrown-with-msg? Exception #"different env.*PORT_TEST_ENV" (tools/repl-start {})))
         (is (false? (get (tools/repl-stop {}) "is_running"))))))))

(deftest persistent-project-repl
  (in-project
   (fn [root events]
     (is (= "not running" (get (tools/repl-status {}) "detail")))
     (is (false? (get (tools/repl-stop {}) "is_running")))
     (is (thrown-with-msg? Exception #"(?i)start" (tools/repl-eval "x" {})))
     (is (true? (get (tools/repl-start {}) "is_running")))
     (is (= "" (get (tools/repl-eval "x=40" {}) "error")))
     (is (= "42" (get (tools/repl-eval "x + 2" {}) "value")))
     (is (some #{:shell-attach} @events) "Each backend process reattaches to the kept shell.")
     (is (= "running" (get (tools/repl-status {}) "detail")))
     (is (thrown-with-msg? Exception #"already running"
                           (tools/repl-start {:upgrade true})))
     (is (str/includes? (get (tools/repl-start {}) "detail") "already running"))
     (is (seq (get (tools/repl-eval "(x + 2" {}) "repairs")))
     (is (thrown-with-msg? Exception #"timed out"
                           (tools/repl-eval "import time; time.sleep(2)" {:timeout-ms 50})))
     (is (= "42" (get (tools/repl-eval "x + 2" {}) "value")))
     (is (false? (get (tools/repl-stop {}) "is_running")))
     (is (false? (get (tools/repl-status {}) "is_running")))
     (is (thrown-with-msg? Exception #"could not|failed|directory"
                           (tools/repl-start {:cwd (str (fs/path root "missing"))}))))))
