Feature: One-page review of candidate clips
  The confirm step is the human's job and the slowest part of the loop — review.html
  puts every candidate clip on a single local page, with rank verdicts when available
  and the suggested confirm command ready to copy. The filesystem stays the UI; the
  page is just a faster lens over review/.

  Scenario: Review page lists every cut clip
    Given a synthetic game video
    And cut candidate clips for 3 events
    When I run review
    Then the review command succeeds
    And the review page exists
    And the review page references 3 clips
    And the output mentions "review.html"

  Scenario: Review page shows rank verdicts when a ranking exists
    Given a synthetic game video
    And cut candidate clips for 3 events
    And a ranking marking event 1 "likely" and event 2 "unlikely"
    When I run review
    Then the review command succeeds
    And the review page mentions "likely"
    And the review page contains the suggested keep command

  Scenario: Review without cut clips explains what to do
    When I run review
    Then the review command fails with exit code 2
    And the error output mentions "cut"
