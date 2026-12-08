-- 使い捨てSQL Server専用。接続先名の検証は外側の受入ハーネスで行う。
USE [master];
IF DB_ID(N'cdc_generic_fixture') IS NOT NULL
    THROW 51001, 'Synthetic CDC database already exists', 1;
CREATE DATABASE [cdc_generic_fixture];
GO
USE [cdc_generic_fixture];
EXEC sys.sp_cdc_enable_db;
GO
CREATE SCHEMA [fresh];
GO
CREATE TABLE [fresh].[meters] (
    [meter_id] int NOT NULL PRIMARY KEY,
    [label] nvarchar(60) NOT NULL,
    [reading] decimal(12,3) NOT NULL,
    [captured_at] datetime2(3) NULL,
    [sample_bytes] varbinary(64) NULL
);
CREATE TABLE [fresh].[channels] (
    [meter_id] int NOT NULL,
    [channel_id] int NOT NULL,
    [label] nvarchar(60) NOT NULL,
    PRIMARY KEY ([meter_id], [channel_id])
);
CREATE TABLE [fresh].[alerts] (
    [label] nvarchar(60) NOT NULL,
    [remark] nvarchar(max) NULL
);
EXEC sys.sp_cdc_enable_table
    @source_schema=N'fresh', @source_name=N'meters',
    @role_name=NULL, @supports_net_changes=0;
EXEC sys.sp_cdc_enable_table
    @source_schema=N'fresh', @source_name=N'channels',
    @role_name=NULL, @supports_net_changes=0;
EXEC sys.sp_cdc_enable_table
    @source_schema=N'fresh', @source_name=N'alerts',
    @role_name=NULL, @supports_net_changes=0;
INSERT INTO [fresh].[meters]
    ([meter_id], [label], [reading], [captured_at], [sample_bytes])
VALUES (101, N'初回', 1.125, '2030-01-01T00:00:00.111', 0x00ff),
       (102, N'後で削除', -2.500, NULL, NULL);
INSERT INTO [fresh].[channels] VALUES (101, 1, N'CH1'), (101, 2, N'CH2');
INSERT INTO [fresh].[alerts] VALUES (N'初期警報', REPLICATE(N'x', 2500));
