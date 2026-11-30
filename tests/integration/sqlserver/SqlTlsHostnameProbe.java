// 使い捨てSQL fixtureへの実JDBC接続だけを試し、秘密や生の例外を出力しない。
import java.sql.DriverManager;
import java.sql.SQLException;
import java.util.Locale;
import java.util.Properties;

final class SqlTlsHostnameProbe {
    public static void main(String[] args) throws Exception {
        if (args.length != 4 || !args[0].matches("[0-9]{1,5}")) {
            System.exit(2);
        }
        var config = new Properties();
        config.load(System.in);
        config.setProperty("trustStorePassword", config.getProperty("truststorePassword"));
        config.remove("truststorePassword");
        config.setProperty("encrypt", "true");
        config.setProperty("trustServerCertificate", "false");
        config.setProperty("hostNameInCertificate", args[1]);
        config.setProperty("trustStore", args[2]);
        config.setProperty("databaseName", args[3]);
        config.setProperty("loginTimeout", "10");
        try (var db = DriverManager.getConnection(
                "jdbc:sqlserver://localhost:" + args[0], config);
             var query = db.createStatement();
             var result = query.executeQuery("SELECT 1")) {
            if (!result.next() || result.getInt(1) != 1) {
                System.exit(2);
            }
        } catch (SQLException failure) {
            for (Throwable cursor = failure; cursor != null; cursor = cursor.getCause()) {
                var message = String.valueOf(cursor.getMessage()).toLowerCase(Locale.ROOT);
                if (message.contains("certificate") &&
                        (message.contains("server name") ||
                         message.contains("subject alternative") ||
                         message.contains("hostname"))) {
                    System.exit(3);
                }
            }
            System.exit(2);
        }
    }
}
