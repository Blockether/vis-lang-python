(ns vis-lang-python.core
  "Call the shared Python tool backend without a Vis Python runtime."
  (:require [babashka.fs :as fs]
            [babashka.process :as child]
            [cheshire.core :as json]
            [clojure.java.io :as io]
            [clojure.string :as str]
            [vis-lang-interface.host :as host]
            [vis-lang-interface.process :as process]
            [vis-lang-python.ruff :as ruff]))

(def ^:private interface-spec
  "vis-lang-interface @ git+https://github.com/Blockether/vis-lang-interface@ca41333392edff33317cf770f795a3b0e80a5f46")

(defn- fail! [message] (throw (ex-info message {})))

(defn- trusted-python-env [state]
  {"UV_NO_PROGRESS" "1"
   "UV_CACHE_DIR" (str (fs/path state "backend-uv" "cache"))
   "UV_PYTHON_INSTALL_DIR" (str (fs/path state "backend-uv" "python"))})

(defn- uv-command []
  (let [uv (or (fs/which "uv") (fail! "Install uv on PATH to run the Python tool backend."))]
    [(str uv) "--no-config" "run" "--no-project" "--isolated" "--python" "3.12"
     "--with" "ruff==0.15.17"]))

(defn- provision-ruff []
  (let [state ((host/api 'state-dir))
        result @(child/process (into (uv-command)
                                     ["python" "-I" "-c" "from ruff.__main__ import find_ruff_bin; print(find_ruff_bin())"])
                               {:dir state :out :string :err :string
                                :extra-env (trusted-python-env state)})
        binary (str/trim (:out result))]
    (when-not (and (zero? (:exit result)) (fs/regular-file? binary))
      (fail! (str "Could not install Ruff with uv. " (str/trim (:err result)))))
    binary))

(defn- backend-command []
  (let [bridge (or (io/resource "bridge.py") (fail! "The Python tool backend is incomplete."))]
    (into (uv-command) ["--with" interface-spec "--with" "vis-agent==0.8.14"
                        "python" "-I" "-u" (str (io/file bridge))])))

(def ^:private cache-env-names
  ["UV_CACHE_DIR" "UV_PYTHON_INSTALL_DIR" "POETRY_CACHE_DIR" "PIP_CACHE_DIR" "UV_OFFLINE"])

(defn- profile []
  (let [config (host/api 'config)
        host-env (host/api 'host-env)]
    {:environment (config "python.environment")
     :dependency-sync (config "python.dependency_sync")
     :hook-env ((host/api 'hook-env))
     :host-env (into {} (keep (fn [name] (when-let [value (host-env name)] [name value])))
                     cache-env-names)}))

(defn- shell-operations []
  (let [start (host/api 'shell!)
        wait (host/api 'shell-wait)
        attach (host/api 'shell-attach)
        cancel (host/api 'shell-cancel!)]
    {"shell" (fn [line cwd env shell-id read-write read-only]
               (start line (cond-> {:cwd cwd :timeout-secs 0}
                             (seq env) (assoc :env env)
                             shell-id (assoc :shell-id shell-id)
                             (seq read-write) (assoc :read-write read-write)
                             (seq read-only) (assoc :read-only read-only))))
     "wait" (fn [id seconds] (wait id (or seconds 300)))
     "attach" attach
     "cancel" cancel}))

(defn- emit! [writer message]
  (.write writer (str (json/generate-string message) "\n"))
  (.flush writer))

(defn- exchange [reader writer request operations]
  (emit! writer request)
  (loop []
    (when-let [line (.readLine reader)]
      (let [{:strs [host args] :as message} (json/parse-string line)]
        (if host
          (do
            (emit! writer (try
                            (if-let [operation (get operations host)]
                              {:value (apply operation args)}
                              {:error "Unknown Python backend host operation."})
                            (catch Exception e {:error (ex-message e)})))
            (recur))
          message)))))

(defn- call-backend [tool args options]
  (let [workspace (or (host/workspace-root) (fail! "This tool needs a Vis workspace."))
        state ((host/api 'state-dir))
        scratch (process/temp-dir)
        operations (shell-operations)
        profile (profile)
        opts (into {} (map (fn [[k v]] [(str/replace (name k) "-" "_") v])) options)
        log (fs/path scratch "python-backend.log")
        command (backend-command)
        backend (child/process command {:dir state :in :pipe :out :pipe :err (fs/file log)
                                        :extra-env (trusted-python-env state)})]
    (try
      (let [message (with-open [writer (io/writer (:in backend) :encoding "UTF-8")
                                reader (io/reader (:out backend) :encoding "UTF-8")]
                      (exchange reader writer
                                {:tool tool :args args :options opts :workspace workspace
                                 :state state :scratch (str scratch) :profile profile} operations))]
        (cond
          (contains? message "result") (get message "result")
          (contains? message "error") (fail! (get message "error"))
          :else (let [detail (str/trim (slurp (fs/file log)))]
                  (fail! (str "Could not provision or run the Python tool backend with uv."
                              (when (seq detail) (str "\n" (subs detail (max 0 (- (count detail) 3000))))))))))
      (finally
        (when (.isAlive ^Process (:proc backend))
          ;; Give the backend time to detach from a kept REPL.
          (when-not (.waitFor ^Process (:proc backend) 1500 java.util.concurrent.TimeUnit/MILLISECONDS)
            (child/destroy-tree backend)))))))

(defn format-code [opts] (ruff/format-code provision-ruff opts))

(defn lint-code [opts] (ruff/lint-code provision-ruff opts))

(defn run-tests [opts] (call-backend "run_tests" [] opts))

(defn repl-start [opts] (call-backend "repl_start" [] opts))

(defn repl-status [opts] (call-backend "repl_status" [] opts))

(defn repl-stop [opts] (call-backend "repl_stop" [] opts))

(defn repl-eval [code opts] (call-backend "repl_eval" [code] opts))
