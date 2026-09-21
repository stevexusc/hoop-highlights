Feature: Auto-capture dataset on confirm
  When the user confirms keeper clips, hoopclips automatically captures
  labeled frame crops into the dataset directory for future ML training.

  Scenario: confirm captures a dataset
    Given a synthetic game video
    And cut candidate clips for 2 events
    When I confirm keeping clip 1 and denying clip 2 capturing to a dataset dir
    Then the manifest has 1 make and 1 non_make row
    And at least one crop PNG exists under the dataset dir

  Scenario: --no-dataset skips capture
    Given a synthetic game video
    And cut candidate clips for 2 events
    When I confirm keeping clip 1 with --no-dataset
    Then no manifest exists under the dataset dir

  Scenario: re-confirming the same game does not duplicate rows
    Given a synthetic game video
    And cut candidate clips for 2 events
    When I confirm keeping clip 1 and denying clip 2 capturing to a dataset dir
    And I re-confirm keeping clip 1 against the same dataset dir
    Then the manifest has 1 make and 1 non_make row
