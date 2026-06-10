Feature: Status shows pipeline progress and the next step
  The workdir is the pipeline state; status reads it and tells the human what to do next.

  Scenario: Status after cutting and confirming reflects the workdir
    Given a synthetic game video
    And cut candidate clips for 3 events
    When I confirm clips 1 and 3
    And I run status
    Then the status command succeeds
    And the output mentions "3 candidate"
    And the output mentions "1 clip(s) awaiting review"
    And the output mentions "2 confirmed"
    And the output mentions "assemble"

  Scenario: Status on a fresh workdir points at detect
    When I run status
    Then the status command succeeds
    And the output mentions "detect"
