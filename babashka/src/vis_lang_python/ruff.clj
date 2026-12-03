(ns vis-lang-python.ruff
  "Format and lint with the project's Ruff, or a separately installed copy."
  (:require [babashka.fs :as fs]
            [cheshire.core :as json]
            [clojure.string :as str]
            [vis-lang-interface.changes :as changes]
            [vis-lang-interface.process :as process]
            [vis-lang-interface.project :as project]
            [vis-lang-interface.results :as results]))

(defn- fail! [message] (throw (ex-info message {})))

(defn- root [cwd paths]
  (project/project-root (or (not-empty cwd) (first paths) ".")
                        ["pyproject.toml" "setup.cfg" "setup.py" "uv.lock" "requirements.txt" ".git"]))

(defn- paths-under [root paths]
  (let [paths (map #(if (fs/absolute? %) % (fs/path root %)) paths)
        files (mapv str (project/source-files paths #{".py" ".pyi"}))]
    (when-not (seq files) (fail! "no Python file in the given paths"))
    files))

(defn- ruff-path [root]
  (some #(when (fs/regular-file? %) %) [(fs/path root ".venv/bin/ruff") (fs/path root "venv/bin/ruff")]))

(defn- with-ruff [root provision f]
  (if-let [ruff (ruff-path root)]
    (f (str ruff) {:cwd (str root)})
    (if-let [ruff (fs/which "ruff")]
      (f (str ruff) {:cwd (str root) :read-only (distinct [ruff (fs/real-path ruff)])})
      (let [dir (process/run-directory "ruff")]
        (try
          (let [copy (fs/copy (provision) (fs/path dir "ruff") {:copy-attributes true})]
            (f (str copy) {:cwd (str root) :read-write [dir]}))
          (finally (fs/delete-tree dir)))))))

(defn- checked [{:keys [exit-code out err] :as done} operation]
  (when-not (#{0 1} exit-code)
    (fail! (str "ruff " operation " failed: " (str/trim (or (not-empty err) out)))))
  done)

(defn- from-stdin [ruff args opts source filename]
  (process/run (into [ruff] (concat args (when filename ["--stdin-filename" filename]) ["-"]))
               (assoc opts :stdin source)))

(defn- formatted [ruff opts source filename]
  (let [{:keys [exit-code out err]} (from-stdin ruff ["format" "--quiet"] opts source filename)]
    (when-not (zero? exit-code)
      (fail! (str "ruff could not format the source: " (str/trim err))))
    out))

(defn- format-files [ruff opts files is-written]
  (if (zero? (:exit-code (checked (process/run (into [ruff "format" "--check" "--quiet"] files) opts)
                                  "format")))
    (results/format-result {:language "python" :changed [] :unchanged files})
    (let [{:keys [changed] :as report}
          (reduce (fn [answer name]
                    (let [before (slurp name :encoding "UTF-8")
                          after (formatted ruff opts before name)]
                      (if (= before after)
                        (update answer :unchanged conj name)
                        (let [[added removed] (changes/line-changes before after)]
                          (when is-written (spit name after :encoding "UTF-8"))
                          (-> answer
                              (update :changed conj name)
                              (update :lines-added + added)
                              (update :lines-removed + removed))))))
                  {:language "python" :changed [] :unchanged [] :lines-added 0 :lines-removed 0}
                  files)]
      (results/format-result (assoc report :is-written (boolean (and is-written (seq changed))))))))

(defn format-code [provision options]
  (let [{:keys [source cwd is-written paths]}
        (project/aliased (merge project/path-aliases {:code :source :write :is-written :written :is-written}) options)
        paths (project/string-list paths)
        root (root cwd paths)]
    (if (seq source)
      (with-ruff root provision
        (fn [ruff opts]
          (let [out (formatted ruff opts source nil)
                [added removed] (changes/line-changes source out)]
            (results/format-result {:language "python" :source out :changed [] :unchanged []
                                    :lines-added added :lines-removed removed}))))
      (let [files (paths-under root paths)]
        (with-ruff root provision #(format-files %1 %2 files is-written))))))

(defn- diagnostics [root report]
  (if (str/blank? report)
    []
    (let [rows (try (json/parse-string report true)
                    (catch Exception _
                      (fail! (str "ruff did not answer with JSON: " (subs report 0 (min 200 (count report)))))))]
      (mapv (fn [{:keys [code filename location message]}]
              (let [code (or code "")
                    name (or filename "")
                    path (cond (= name "-") "<stdin>"
                               (and (seq name) (fs/starts-with? name root)) (str (fs/relativize root name))
                               :else name)
                    error? (or (empty? code) (= "invalid-syntax" code)
                               (some #(str/starts-with? code %) ["E9" "F6" "F7" "F8"]))]
                (results/diagnostic {:path path :line (or (:row location) 0)
                                     :column (or (:column location) 0) :level (if error? "error" "warning")
                                     :message (or message "") :rule code})))
            rows))))

(defn lint-code [provision options]
  (let [{:keys [source cwd is-fixed paths]}
        (project/aliased (merge project/path-aliases {:code :source :fix :is-fixed :fixed :is-fixed}) options)
        paths (project/string-list paths)
        root (root cwd paths)
        args ["check" "--output-format" "json" "--quiet"]
        result (fn [done n]
                 (results/lint-result {:language "python" :files n
                                       :diagnostics (diagnostics root (:out (checked done "check")))}))]
    (if (seq source)
      (do
        (when is-fixed (fail! "is_fixed rewrites files; pass paths to apply fixes"))
        (with-ruff root provision #(result (from-stdin %1 args %2 source nil) 1)))
      (let [files (paths-under root paths)]
        (with-ruff root provision
          (fn [ruff opts]
            (when is-fixed
              (process/run (into [ruff "check" "--fix-only" "--quiet"] files) opts))
            (result (process/run (into [ruff] (concat args files)) opts) (count files))))))))
