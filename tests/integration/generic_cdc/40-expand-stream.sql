-- 対象追加の明示照合が完了してから、追加テーブルのnullable値を検証する。
USE [cdc_generic_fixture];
IF DB_NAME() <> N'cdc_generic_fixture'
    THROW 51004, 'Synthetic CDC database mismatch', 1;
INSERT INTO [fresh].[segments] VALUES (9001, N'追加表', N'追記'),
                                      (9002, N'Null列', NULL);
INSERT INTO [stage area].[計測点] VALUES (9101,N'空白schemaと日本語表');
