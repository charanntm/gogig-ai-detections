-- Required before /analyze can write any TaskActionResults row: actionName
-- is a NOT NULL foreign key into Actions.actionName, so a row for
-- 'ai_analysis' must exist first. maxAttempts is unused by this
-- service — it's only consulted by gogig-detections' actionState retry
-- loop, which this action never goes through — but the column has no
-- default-free path around it.
INSERT IGNORE INTO Actions (actionName, maxAttempts, isActive) VALUES ('ai_analysis', 1, 1);
