(ns vis-lang-python.test-runner
  (:require [clojure.test :as test]
            [vis-lang-python.core-test]))

(defn -main [& _]
  (let [{:keys [fail error]} (test/run-tests 'vis-lang-python.core-test)]
    (when (pos? (+ fail error)) (System/exit 1))))
