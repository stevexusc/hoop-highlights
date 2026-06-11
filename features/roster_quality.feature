Feature: Roster evidence quality
  On real footage the roster includes non-player motion — the ball, shadows, court
  lines. One thumbnail per color was not enough evidence to pick reliably, and small
  fast objects (the ball) deserve an honest hint, not silent inclusion.

  Scenario: Players seen at several times get several thumbnails
    Given a synthetic players video with a red player and a blue player
    When I run players scan
    Then the players command succeeds
    And each roster player has at least 2 thumbnail

  Scenario: A small fast-moving object is hinted as possibly the ball
    Given a synthetic players video with a red player and a small orange ball
    When I run players scan
    Then the players command succeeds
    And the roster lists 2 players
    And the "orange" roster entry has a ball hint
    And the "red" roster entry has no ball hint
