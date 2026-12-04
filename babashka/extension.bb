;; Generate vis-extension.json with Vis implementation/print-manifest!.
(ns vis-lang-python.extension
  (:require [vis-lang-python.core :as tools]))

(defn- format-code
  "Format Python with the project's ruff, or the bundled one.

With source, the formatted text comes back and nothing is written. With
paths, the result lists the files that differ, and is_written rewrites
them. Raises ToolMissing when no ruff is installed and ValueError when
neither source nor paths are given."
  [opts]
  (tools/format-code opts))

(defn- lint-code
  "Lint Python with ruff and report every finding it located.

Findings keep ruff's own rule codes. Syntax errors and undefined names
are reported as errors, and every other rule as a warning. With source,
that text is linted under the project's settings, and its findings are
reported against `<stdin>`. Nothing is written then, so is_fixed needs
paths. Raises ToolMissing when no ruff is installed, and ValueError when
neither source nor paths are given."
  [opts]
  (tools/lint-code opts))

(defn- run-tests
  "Run pytest under the project's own interpreter, or the shared one.

Counts and failures come from the JUnit report pytest writes. With
coverage, pytest runs under the project's coverage.py with branches. The
result's coverage gives each file's covered lines and branches, and its
gaps: the lines and branches that never ran. The run writes
`coverage.json`, which `graphify crap` reads. Without coverage.py, the
tests still run and the output says why coverage is missing. With
`python.dependency_sync: never`, a project without pytest borrows the
pytest of the Vis shared packages, and the output says so. Raises
ToolMissing when the project has no pytest and ToolTimeout when the run
outlives timeout_s. The tests get the variables that a `before` op hook on
`py.run_tests` adds with `hooks.env`.

In Babashka, the shared profile uses a separate environment that uv creates in the extension state directory."
  [opts]
  (tools/run-tests opts))

(defn- repl-start
  "Start a persistent interpreter for this directory, or keep the live one.

A new REPL first gets the project's dependencies: pyproject.toml with the uv
that Vis ships, else requirements.txt into .venv, which is made when absent.
When the project's python.environment is shared, they go to Vis shared
packages and vis-agent python --shared is used. Nothing runs when the files
did not change after the last installation. With upgrade=True, this one
start installs the newest versions that the files allow: a pinned version
stays, and a uv project gets its uv.lock upgraded. A project environment
without pip gets the pip of its own Python, so python -m pip install works
in the REPL; in a shared REPL, Vis points that pip at its shared packages.
The detail says what was done, and for an upgrade it names the changed
packages.
A failed installation is reported there with a path to the installer log.
The REPL then runs on the environment that exists. With
`python.dependency_sync: never`, the REPL uses the existing interpreter
without an installer and refuses `upgrade=True`. Without dependency files the
interpreter is Poetry, a local virtualenv or python3, in that order. A live
REPL is never replaced, because its globals are the work: with
upgrade=True it is refused, so stop it first. The interpreter
gets the variables that a `before` op hook on `py.repl_start` adds with
`hooks.env`; a live REPL that runs with other variables is refused. Raises
RuntimeError when the interpreter fails its startup handshake, or when the
installation fails and no environment exists.

In Babashka, uv on PATH prepares the shared environment in the extension state directory. Projects that select the shared profile reuse it."
  [opts]
  (tools/repl-start opts))

(defn- repl-status
  "Whether this directory has a live interpreter, and what launched it."
  [opts]
  (tools/repl-status opts))

(defn- repl-stop
  "Stop this directory's interpreter. Safe when none is running."
  [opts]
  (tools/repl-stop opts))

(defn- repl-eval
  "Evaluate code in the live interpreter, keeping globals between calls.

The value of a trailing expression comes back as its repr, laid out by
pprint when it is long. The result also carries anything the code
printed, and the code as ruff formats it. Start the REPL first.
Evaluating without one raises ReplError, and so does an evaluation that
takes longer than timeout_ms. A timeout interrupts the code with
KeyboardInterrupt. Code that does not stop keeps the REPL busy:
repl_status says so, and the next eval raises without running. Code
that does not parse runs nothing. A safe repair, such as a missing
closer, is evaluated instead and listed in `repairs`. Without one, the
error says where the code stops parsing."
  [code opts]
  (tools/repl-eval code opts))

{:vis/extension
 {:name "vis-lang-python"
  :version "2.0.2"
  :description "Python tools: ruff formatting and lint, pytest runs and a managed project REPL."
  :category :tools
  :alias :py
  :prompts {:python "Python tools, not shell (signatures: doc(name)):
- Format -> py.format_code
- Lint -> py.lint_code
- Test without REPL -> py.run_tests (coverage=True: gaps per file)
- Start with project dependencies -> py.repl_start (install failures in detail)
- Find a live REPL -> py.repl_status (it persists between calls)
- Evaluate with project packages -> py.repl_eval after start (not sandbox Python)
- End REPL -> py.repl_stop"
            :babashka "Use the Python tools instead of shell (signatures: (doc 'py/tool)):
- Format -> (py/format-code {:source \"x=1\"})
- Lint -> (py/lint-code {:paths [\"src\"]})
- Test without a REPL -> (py/run-tests {:coverage true})
- Start with project dependencies -> (py/repl-start {})
- Find a live REPL -> (py/repl-status {})
- Evaluate with project packages -> (py/repl-eval \"x + 1\" {}) after start
- End the REPL -> (py/repl-stop {})"}
  :env ["UV_CACHE_DIR" "UV_PYTHON_INSTALL_DIR" "POETRY_CACHE_DIR" "PIP_CACHE_DIR" "UV_OFFLINE"]
  :settings []
  :skills []
  :implementations {:python {:entry "extension.py"}}
  :tools [{:id :format_code
           :fn #'format-code
           :tag :mutation
           :activity {:presenter :format :label "Format Python code" :show-start false}
           :parameters [{:name :paths
                         :type [:array :string :null]
                         :required false
                         :doc "Files or directories to format."
                         :default []
                         :aliases ["path" "file" "files"]}
                        {:name :source
                         :type :string
                         :required false
                         :doc "Format this text instead of files."
                         :default ""
                         :aliases ["code"]}
                        {:name :cwd
                         :type :string
                         :required false
                         :doc "Project directory; inferred from paths when empty."
                         :default ""}
                        {:name :is_written
                         :type :boolean
                         :required false
                         :doc "Rewrite the files that differ."
                         :default false
                         :aliases ["write" "written"]}]
           :result {"$ref" "https://vis.blockether.com/schema/language-result.json#/$defs/format_result"}}
          {:id :lint_code
           :fn #'lint-code
           :tag :verification
           :activity {:presenter :lint :label "Lint Python code"}
           :parameters [{:name :paths
                         :type [:array :string :null]
                         :required false
                         :doc "Files or directories to lint."
                         :default []
                         :aliases ["path" "file" "files"]}
                        {:name :source
                         :type :string
                         :required false
                         :doc "Lint this text instead of files."
                         :default ""
                         :aliases ["code"]}
                        {:name :cwd
                         :type :string
                         :required false
                         :doc "Project directory; inferred from paths when empty."
                         :default ""}
                        {:name :is_fixed
                         :type :boolean
                         :required false
                         :doc "Apply ruff's safe fixes first."
                         :default false
                         :aliases ["fix" "fixed"]}]
           :result {"$ref" "https://vis.blockether.com/schema/language-result.json#/$defs/lint_result"}}
          {:id :run_tests
           :fn #'run-tests
           :tag :verification
           :activity {:presenter :tests :label "Run Python tests"}
           :parameters [{:name :paths
                         :type [:array :string :null]
                         :required false
                         :doc "Test files or directories; pytest discovers when empty."
                         :default []
                         :aliases ["path" "file" "files"]}
                        {:name :cwd
                         :type :string
                         :required false
                         :doc "Project directory; inferred from paths when empty."
                         :default ""}
                        {:name :keyword
                         :type :string
                         :required false
                         :doc "Value for pytest's -k selection."
                         :default ""
                         :aliases ["k" "keywords"]}
                        {:name :max_failures
                         :type :integer
                         :required false
                         :doc "Stop after this many failures (pytest --maxfail); 0 runs every test."
                         :default 0
                         :aliases ["maxfail" "max_fail"]}
                        {:name :coverage
                         :type :boolean
                         :required false
                         :doc "Also measure coverage: lines, branches and gaps (coverage.py)."
                         :default false}
                        {:name :timeout_s
                         :type :integer
                         :required false
                         :doc "Seconds before the run is abandoned."
                         :default 900}]
           :result {"$ref" "https://vis.blockether.com/schema/language-result.json#/$defs/test_result"}}
          {:id :repl_start
           :fn #'repl-start
           :tag :mutation
           :activity {:presenter :generic :label "Start Python REPL"}
           :parameters [{:name :cwd
                         :type :string
                         :required false
                         :doc "Project directory to run the interpreter in."
                         :default ""}
                        {:name :upgrade
                         :type :boolean
                         :required false
                         :doc "Install the newest versions that the dependency files allow."
                         :default false}]
           :result {"$ref" "https://vis.blockether.com/schema/language-result.json#/$defs/repl_session"}}
          {:id :repl_status
           :fn #'repl-status
           :tag :observation
           :activity {:presenter :generic :label "Check Python REPL" :show-start false}
           :parameters [{:name :cwd
                         :type :string
                         :required false
                         :doc "Project directory the interpreter runs in."
                         :default ""}]
           :result {"$ref" "https://vis.blockether.com/schema/language-result.json#/$defs/repl_session"}}
          {:id :repl_stop
           :fn #'repl-stop
           :tag :mutation
           :activity {:presenter :generic :label "Stop Python REPL" :show-start false}
           :parameters [{:name :cwd
                         :type :string
                         :required false
                         :doc "Project directory the interpreter runs in."
                         :default ""}]
           :result {"$ref" "https://vis.blockether.com/schema/language-result.json#/$defs/repl_session"}}
          {:id :repl_eval
           :fn #'repl-eval
           :tag :mutation
           :activity {:presenter :repl :label "Evaluate in Python REPL"}
           :parameters [{:name :code :type :string :required true :doc "Python source to evaluate."}
                        {:name :cwd
                         :type :string
                         :required false
                         :doc "Project directory the interpreter runs in."
                         :default ""}
                        {:name :timeout_ms
                         :type :integer
                         :required false
                         :doc "Milliseconds to wait for the answer."
                         :default 30000}]
           :result {"$ref" "https://vis.blockether.com/schema/language-result.json#/$defs/repl_result"}}]}}
