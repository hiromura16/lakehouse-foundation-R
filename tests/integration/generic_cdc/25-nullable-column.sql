-- 新しい物理列と、既存capture instanceの固定列契約を別々に検証。
USE [cdc_generic_fixture];
IF DB_NAME() <> N'cdc_generic_fixture'
    THROW 51006, 'Synthetic CDC database mismatch', 1;
ALTER TABLE [fresh].[meters] ADD [physical_nullable_note] nvarchar(32) NULL;
GO
IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id=OBJECT_ID(N'fresh.meters')
      AND name=N'physical_nullable_note' AND is_nullable=1
)
    THROW 51007, 'Synthetic fixture nullable column missing', 1;
IF (SELECT COUNT(*) FROM cdc.change_tables
    WHERE source_object_id=OBJECT_ID(N'fresh.meters')) <> 1
    THROW 51008, 'Synthetic capture count mismatch', 1;
IF EXISTS (
    SELECT 1 FROM cdc.captured_columns AS col
    JOIN cdc.change_tables AS ct ON ct.object_id=col.object_id
    WHERE ct.source_object_id=OBJECT_ID(N'fresh.meters')
      AND col.column_name=N'physical_nullable_note'
)
    THROW 51009, 'Existing capture unexpectedly changed', 1;
INSERT INTO [fresh].[meters] ([meter_id],[label],[reading],[physical_nullable_note])
VALUES (104,N'Physical nullable check',4.125,N'Only in source table');
GO
