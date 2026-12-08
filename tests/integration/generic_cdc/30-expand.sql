-- 対象拡張。移行実行と既存ソースをブロックしないことは別々に確認する。
USE [cdc_generic_fixture];
IF DB_NAME() <> N'cdc_generic_fixture'
    THROW 51003, 'Synthetic CDC database mismatch', 1;
CREATE TABLE [fresh].[segments] (
    [segment_id] int NOT NULL PRIMARY KEY,
    [label] nvarchar(60) NOT NULL,
    [annotation] nvarchar(60) NULL
);
EXEC sys.sp_cdc_enable_table
    @source_schema=N'fresh', @source_name=N'segments',
    @role_name=NULL, @supports_net_changes=0;
GO
CREATE SCHEMA [stage area];
GO
CREATE TABLE [stage area].[計測点] (
    [station_id] int NOT NULL PRIMARY KEY,
    [label] nvarchar(60) NOT NULL
);
EXEC sys.sp_cdc_enable_table
    @source_schema=N'stage area', @source_name=N'計測点',
    @role_name=NULL, @supports_net_changes=0;
GO
