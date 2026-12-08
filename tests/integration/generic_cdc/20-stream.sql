-- Initial snapshot の受入後に、単一トランザクションで変更を投入する。
USE [cdc_generic_fixture];
IF DB_NAME() <> N'cdc_generic_fixture'
    THROW 51002, 'Synthetic CDC database mismatch', 1;
BEGIN TRANSACTION;
UPDATE [fresh].[meters] SET [label] = N'更新', [reading] = 6.750
WHERE [meter_id] = 101;
DELETE FROM [fresh].[meters] WHERE [meter_id] = 102;
INSERT INTO [fresh].[meters] ([meter_id], [label], [reading])
VALUES (103, N'新規', 3.250);
UPDATE [fresh].[channels] SET [label] = N'CH2更新'
WHERE [meter_id] = 101 AND [channel_id] = 2;
DELETE FROM [fresh].[channels] WHERE [meter_id] = 101 AND [channel_id] = 1;
INSERT INTO [fresh].[alerts] VALUES (N'追加警報', NULL);
COMMIT;
