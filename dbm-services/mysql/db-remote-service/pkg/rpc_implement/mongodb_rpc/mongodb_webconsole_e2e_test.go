//go:build e2e

package mongodb_rpc

import (
	"context"
	"strings"
	"testing"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

func TestMongoWebConsoleE2EReplicaSetMongosh(t *testing.T) {
	bins := resolveE2EBins(t)
	if bins.mongosh == "" {
		t.Skip("mongosh not found")
	}
	prependPATH(t, bins)
	ensureE2EServer(t)
	cluster := startReplicaSet(t, bins)

	t.Run("hidden secondary show dbs and query", func(t *testing.T) {
		token := uniqueToken("rs-show")
		req := cluster.baseReq(token, "show dbs")
		resp, _ := postMongoRPC(t, req)
		mustOK(t, resp)
		if !strings.Contains(resp.Data, ConnectToServerMsg) {
			t.Fatalf("first response missing connect message: %q", resp.Data)
		}
		if strings.Contains(resp.Data, "[direct:") {
			t.Fatalf("mongosh prompt was not stripped: %q", resp.Data)
		}
		if !strings.Contains(resp.Data, e2eTestDB) && !strings.Contains(resp.Data, "admin") {
			t.Fatalf("show dbs output unexpected: %q", resp.Data)
		}

		req.Command = `db.getSiblingDB("` + e2eTestDB + `").` + e2eTestColl + `.find().toArray()`
		resp, _ = postMongoRPC(t, req)
		mustOK(t, resp)
		if !strings.Contains(resp.Data, e2eTestDocValue) {
			t.Fatalf("query missing seeded document: %q", resp.Data)
		}
		if strings.Contains(resp.Data, "[direct:") {
			t.Fatalf("mongosh prompt was not stripped: %q", resp.Data)
		}

		roles := webconsoleRoles(t, cluster.primary, e2eWebUser)
		if len(roles) != 1 || roles[0] != readAnyDatabase {
			t.Fatalf("replica set webconsole roles = %v, want [%s]", roles, readAnyDatabase)
		}
	})

	t.Run("session state persists", func(t *testing.T) {
		token := uniqueToken("rs-session")
		req := cluster.baseReq(token, "x = 10\nuse "+e2eTestDB)
		first, _ := postMongoRPC(t, req)
		mustOK(t, first)

		req.Command = "x = x + 1; print(x); print(db.getName())"
		second, _ := postMongoRPC(t, req)
		mustOK(t, second)
		if !strings.Contains(second.Data, "11") || !strings.Contains(second.Data, e2eTestDB) {
			t.Fatalf("session state not preserved: %q", second.Data)
		}
		if second.SessionReqCount <= first.SessionReqCount {
			t.Fatalf("session_req_count did not increase: first=%d second=%d", first.SessionReqCount, second.SessionReqCount)
		}

		req.Command = "x = x + 1; print(x)"
		third, _ := postMongoRPC(t, req)
		mustOK(t, third)
		if !strings.Contains(third.Data, "12") {
			t.Fatalf("session variable not preserved: %q", third.Data)
		}
	})

	t.Run("readonly user cannot write", func(t *testing.T) {
		token := uniqueToken("rs-write")
		req := cluster.baseReq(token, `db.getSiblingDB("`+e2eTestDB+`").`+e2eTestColl+`.insertOne({v:"nope"})`)
		resp, _ := postMongoRPC(t, req)
		mustOK(t, resp)
		lower := strings.ToLower(resp.Data)
		if !strings.Contains(lower, "not authorized") && !strings.Contains(lower, "unauthorized") {
			t.Fatalf("expected write to be rejected, got %q", resp.Data)
		}

		req.Command = "db.getName()"
		resp, _ = postMongoRPC(t, req)
		mustOK(t, resp)
		if strings.TrimSpace(resp.Data) == "" {
			t.Fatal("session died after rejected write")
		}
	})

	t.Run("secondaryPreferred on primary", func(t *testing.T) {
		token := uniqueToken("rs-pref")
		req := cluster.baseReq(token, "db.getSiblingDB(\""+e2eTestDB+"\")."+e2eTestColl+".find().toArray()")
		req.Address = cluster.primary
		req.ReadPreference = "secondaryPreferred"
		resp, _ := postMongoRPC(t, req)
		mustOK(t, resp)
		if !strings.Contains(resp.Data, e2eTestDocValue) {
			t.Fatalf("primary query missing document: %q", resp.Data)
		}
	})

	t.Run("one off direct query", func(t *testing.T) {
		token := uniqueToken("rs-oneoff")
		req := cluster.baseReq(token, "db.getSiblingDB(\""+e2eTestDB+"\")."+e2eTestColl+".find().toArray()")
		req.Address = cluster.primary
		req.ReadPreference = "direct"
		req.OneOff = 1
		resp, _ := postMongoRPC(t, req)
		mustOK(t, resp)
		if strings.Contains(resp.Data, ConnectToServerMsg) {
			t.Fatalf("one_off response should not include connect message: %q", resp.Data)
		}
		if !strings.Contains(resp.Data, e2eTestDocValue) {
			t.Fatalf("one_off query missing document: %q", resp.Data)
		}

		req.OneOff = 0
		req.Command = "db.getName()"
		resp, _ = postMongoRPC(t, req)
		mustOK(t, resp)
		if !strings.Contains(resp.Data, ConnectToServerMsg) {
			t.Fatalf("session after one_off should start a new shell: %q", resp.Data)
		}
	})
}

func TestMongoWebConsoleE2EReplicaSetSpecialPassword(t *testing.T) {
	bins := resolveE2EBins(t)
	if bins.mongosh == "" {
		t.Skip("mongosh not found")
	}
	prependPATH(t, bins)
	ensureE2EServer(t)
	cluster := startReplicaSet(t, bins)

	token := uniqueToken("rs-special")
	req := cluster.baseReq(token, "show dbs")
	req.Password = e2eSpecialPass
	resp, _ := postMongoRPC(t, req)
	mustOK(t, resp)
	if !strings.Contains(resp.Data, "admin") && !strings.Contains(resp.Data, e2eTestDB) {
		t.Fatalf("special password login failed: %q", resp.Data)
	}
	if strings.Contains(resp.Data, e2eSpecialPass) || strings.Contains(resp.Data, EncodeURIComponent(e2eSpecialPass)) {
		t.Fatalf("special password leaked in response: %q", resp.Data)
	}
}

func TestMongoWebConsoleE2EReplicaSetErrors(t *testing.T) {
	bins := resolveE2EBins(t)
	if bins.mongosh == "" {
		t.Skip("mongosh not found")
	}
	prependPATH(t, bins)
	ensureE2EServer(t)
	cluster := startReplicaSet(t, bins)

	t.Run("password drift surfaces shell stderr", func(t *testing.T) {
		seedToken := uniqueToken("rs-drift-seed")
		seed := cluster.baseReq(seedToken, "db.getName()")
		resp, _ := postMongoRPC(t, seed)
		mustOK(t, resp)

		token := uniqueToken("rs-drift")
		wrong := "WrongLeak@Pass99"
		bad := cluster.baseReq(token, "db.getName()")
		bad.Password = wrong
		failed, elapsed := postMongoRPC(t, bad)
		if failed.Code != 0 {
			t.Fatalf("error responses keep code 0, got %d", failed.Code)
		}
		combined := failed.Data + "\n" + failed.ErrorMsg
		if strings.Contains(combined, "chan closed") && !strings.Contains(combined, "Authentication failed") {
			t.Fatalf("startup error was swallowed: data=%q error_msg=%q", failed.Data, failed.ErrorMsg)
		}
		if !strings.Contains(combined, "mongosh exited (exit status 1)") {
			t.Fatalf("expected mongosh exit status in error, got data=%q error_msg=%q", failed.Data, failed.ErrorMsg)
		}
		if !strings.Contains(combined, "Authentication failed") {
			t.Fatalf("expected Authentication failed, got data=%q error_msg=%q", failed.Data, failed.ErrorMsg)
		}
		if strings.Contains(combined, wrong) || strings.Contains(combined, EncodeURIComponent(wrong)) {
			t.Fatalf("password leaked in startup error: %q", combined)
		}
		if elapsed > 8*time.Second {
			t.Fatalf("startup failure took too long: %s", elapsed)
		}

		retry := cluster.baseReq(token, "db.getName()")
		retry.Domain = bad.Domain
		okResp, _ := postMongoRPC(t, retry)
		mustOK(t, okResp)
	})

	t.Run("wrong password captures authentication failure reason", func(t *testing.T) {
		// Ensure _webconsoleuser already exists with the correct password.
		seedToken := uniqueToken("rs-wrong-seed")
		seed := cluster.baseReq(seedToken, "db.getName()")
		resp, _ := postMongoRPC(t, seed)
		mustOK(t, resp)

		token := uniqueToken("rs-wrong-pwd")
		wrong := "DefinitelyWrongPwd#404"
		bad := cluster.baseReq(token, "show dbs")
		bad.Password = wrong
		failed, elapsed := postMongoRPC(t, bad)

		if failed.Code != 0 {
			t.Fatalf("error responses keep code 0, got %d", failed.Code)
		}
		if failed.ErrorMsg == "" {
			t.Fatalf("expected error_msg to carry the failure reason, got empty; data=%q", failed.Data)
		}
		if !strings.HasPrefix(failed.Data, "disconnect. error:") {
			t.Fatalf("expected disconnect. error: prefix in data, got %q", failed.Data)
		}
		// The API must surface the shell auth failure itself, not the old opaque "chan closed".
		if !strings.Contains(failed.ErrorMsg, "Authentication failed") {
			t.Fatalf("error_msg missing Authentication failed: %q", failed.ErrorMsg)
		}
		if !strings.Contains(failed.Data, "Authentication failed") {
			t.Fatalf("data missing Authentication failed: %q", failed.Data)
		}
		if !strings.Contains(failed.ErrorMsg, "mongosh exited (exit status 1)") {
			t.Fatalf("error_msg missing mongosh exit status: %q", failed.ErrorMsg)
		}
		if strings.Contains(failed.ErrorMsg, "chan closed") && !strings.Contains(failed.ErrorMsg, "Authentication failed") {
			t.Fatalf("startup failure reason was swallowed into chan closed: %q", failed.ErrorMsg)
		}
		if strings.Contains(failed.ErrorMsg, wrong) || strings.Contains(failed.Data, wrong) ||
			strings.Contains(failed.ErrorMsg, EncodeURIComponent(wrong)) ||
			strings.Contains(failed.Data, EncodeURIComponent(wrong)) {
			t.Fatalf("wrong password leaked in response: data=%q error_msg=%q", failed.Data, failed.ErrorMsg)
		}
		if elapsed > 8*time.Second {
			t.Fatalf("wrong-password startup failure took too long: %s", elapsed)
		}

		// Same session token with the correct password must start a fresh shell successfully.
		retry := cluster.baseReq(token, "db.getName()")
		retry.Domain = bad.Domain
		okResp, _ := postMongoRPC(t, retry)
		mustOK(t, okResp)
		if !strings.Contains(okResp.Data, ConnectToServerMsg) {
			t.Fatalf("expected a new shell after auth failure, got %q", okResp.Data)
		}
	})

	t.Run("invalid input keeps session", func(t *testing.T) {
		token := uniqueToken("rs-invalid")
		req := cluster.baseReq(token, "db.getName()")
		resp, _ := postMongoRPC(t, req)
		mustOK(t, resp)

		req.Command = "db.foo.find({"
		bad, _ := postMongoRPC(t, req)
		combined := bad.Data + "\n" + bad.ErrorMsg
		if !strings.Contains(combined, "invalid input") {
			t.Fatalf("expected invalid input, got data=%q error_msg=%q", bad.Data, bad.ErrorMsg)
		}

		req.Command = "print('still-alive')"
		okResp, _ := postMongoRPC(t, req)
		mustOK(t, okResp)
		if !strings.Contains(okResp.Data, "still-alive") {
			t.Fatalf("session did not survive invalid input: %q", okResp.Data)
		}
		if strings.Contains(okResp.Data, ConnectToServerMsg) {
			t.Fatalf("invalid input restarted the shell: %q", okResp.Data)
		}
	})

	t.Run("command timeout rebuilds session", func(t *testing.T) {
		token := uniqueToken("rs-timeout")
		req := cluster.baseReq(token, "db.getName()")
		resp, _ := postMongoRPC(t, req)
		mustOK(t, resp)

		req.Command = "sleep(3000)"
		req.Timeout = 1
		timedOut, _ := postMongoRPC(t, req)
		combined := timedOut.Data + "\n" + timedOut.ErrorMsg
		if !strings.Contains(combined, "timeout") {
			t.Fatalf("expected timeout, got data=%q error_msg=%q", timedOut.Data, timedOut.ErrorMsg)
		}

		req.Command = "print('after-timeout')"
		req.Timeout = 20
		okResp, _ := postMongoRPC(t, req)
		mustOK(t, okResp)
		if !strings.Contains(okResp.Data, "after-timeout") {
			t.Fatalf("session was not rebuilt after timeout: %q", okResp.Data)
		}
	})

	t.Run("same session rejects concurrent command", func(t *testing.T) {
		token := uniqueToken("rs-busy")
		req := cluster.baseReq(token, "db.getName()")
		resp, _ := postMongoRPC(t, req)
		mustOK(t, resp)

		slowDone := make(chan QueryResp, 1)
		go func() {
			slowReq := req
			slowReq.Command = "sleep(2500)"
			slowReq.Timeout = 10
			slow, _ := postMongoRPC(t, slowReq)
			slowDone <- slow
		}()
		time.Sleep(400 * time.Millisecond)

		busyReq := req
		busyReq.Command = "db.getName()"
		busy, _ := postMongoRPC(t, busyReq)
		if !strings.Contains(busy.Data+"\n"+busy.ErrorMsg, "is busy") {
			t.Fatalf("expected busy rejection, got data=%q error_msg=%q", busy.Data, busy.ErrorMsg)
		}
		select {
		case slow := <-slowDone:
			mustOK(t, slow)
		case <-time.After(15 * time.Second):
			t.Fatal("slow command did not finish")
		}
	})
}

func TestMongoWebConsoleE2EReplicaSetLegacyMongo(t *testing.T) {
	bins := resolveE2EBins(t)
	if bins.mongo == "" {
		t.Skip("legacy mongo shell not found")
	}
	prependPATH(t, bins)
	ensureE2EServer(t)
	cluster := startReplicaSet(t, bins)

	token := uniqueToken("rs-legacy")
	req := cluster.baseReq(token, "show dbs")
	req.Version = "4.2.19"
	resp, _ := postMongoRPC(t, req)
	mustOK(t, resp)
	if !strings.Contains(resp.Data, "admin") && !strings.Contains(resp.Data, e2eTestDB) {
		t.Fatalf("legacy mongo show dbs unexpected: %q", resp.Data)
	}

	req.Command = "var x = 7; x = x + 1; print(x)"
	resp, _ = postMongoRPC(t, req)
	mustOK(t, resp)
	if !strings.Contains(resp.Data, "8") {
		t.Fatalf("legacy mongo command failed: %q", resp.Data)
	}

	req.Command = "print(x)"
	resp, _ = postMongoRPC(t, req)
	mustOK(t, resp)
	if !strings.Contains(resp.Data, "8") {
		t.Fatalf("legacy mongo session state lost: %q", resp.Data)
	}

	wrong := "WrongLegacyPass99"
	bad := req
	bad.Token = uniqueToken("rs-legacy-bad")
	bad.Password = wrong
	bad.Command = "db.getName()"
	failed, _ := postMongoRPC(t, bad)
	combined := failed.Data + "\n" + failed.ErrorMsg
	if strings.Contains(combined, "chan closed") && !strings.Contains(strings.ToLower(combined), "auth") {
		t.Fatalf("legacy startup error was swallowed: data=%q error_msg=%q", failed.Data, failed.ErrorMsg)
	}
	if !strings.Contains(combined, "mongo exited (exit status 1)") && !strings.Contains(strings.ToLower(combined), "auth") {
		t.Fatalf("expected legacy auth failure, got data=%q error_msg=%q", failed.Data, failed.ErrorMsg)
	}
	if strings.Contains(combined, wrong) {
		t.Fatalf("legacy password leaked: %q", combined)
	}
}

func TestMongoWebConsoleE2EShardedCluster(t *testing.T) {
	bins := resolveE2EBins(t)
	if bins.mongosh == "" {
		t.Skip("mongosh not found")
	}
	if bins.mongos == "" {
		t.Skip("mongos not found")
	}
	prependPATH(t, bins)
	ensureE2EServer(t)
	cluster := startShardedCluster(t, bins)

	token := uniqueToken("sh-status")
	req := cluster.baseReq(token, "sh.status()")
	req.Address = cluster.mongosAddr
	req.ClusterType = ClusterTypeShardedCluster
	req.SetName = cluster.setName
	req.Version = cluster.version
	req.Timeout = 45
	if !majorAtLeast44(cluster.version) {
		req.Version = "6.0.24"
	}
	resp, _ := postMongoRPC(t, req)
	mustOK(t, resp)
	if !strings.Contains(resp.Data, ConnectToServerMsg) {
		t.Fatalf("sharded first response missing connect message: %q", resp.Data)
	}
	if strings.Contains(resp.Data, "[direct:") {
		t.Fatalf("mongos prompt was not stripped: %q", resp.Data)
	}
	lower := strings.ToLower(resp.Data)
	if strings.Contains(lower, "not authorized") || strings.Contains(lower, "unauthorized") {
		t.Fatalf("sh.status was not authorized: %q", resp.Data)
	}
	if !strings.Contains(lower, "shard") && !strings.Contains(resp.Data, "mongos") {
		t.Fatalf("sh.status output unexpected: %q", resp.Data)
	}

	req.Command = `db.getSiblingDB("` + e2eTestDB + `").` + e2eTestColl + `.find().toArray()`
	resp, _ = postMongoRPC(t, req)
	mustOK(t, resp)
	if !strings.Contains(resp.Data, e2eTestDocValue) {
		t.Fatalf("sharded query missing document: %q", resp.Data)
	}

	roles := webconsoleRoles(t, cluster.mongosAddr, e2eWebUser)
	if !containsRole(roles, readAnyDatabase) || !containsRole(roles, webconsoleShStatusRole) {
		t.Fatalf("sharded webconsole roles = %v, want %s and %s", roles, readAnyDatabase, webconsoleShStatusRole)
	}

	// Upgrade path: drop the custom role grant, leave only readAnyDatabase, then reconnect.
	dropWebconsoleCustomRole(t, cluster.mongosAddr)
	upgradeToken := uniqueToken("sh-upgrade")
	upgrade := req
	upgrade.Token = upgradeToken
	upgrade.Domain = "e2e." + upgradeToken + ".db"
	upgrade.Command = "sh.status()"
	resp, _ = postMongoRPC(t, upgrade)
	mustOK(t, resp)
	lower = strings.ToLower(resp.Data)
	if strings.Contains(lower, "not authorized") || strings.Contains(lower, "unauthorized") {
		t.Fatalf("sh.status still unauthorized after role upgrade: %q", resp.Data)
	}
	roles = webconsoleRoles(t, cluster.mongosAddr, e2eWebUser)
	if !containsRole(roles, webconsoleShStatusRole) {
		t.Fatalf("custom role was not granted on upgrade, roles=%v", roles)
	}
}

func majorAtLeast44(version string) bool {
	return isMongoVersionAtLeast44(version)
}

func containsRole(roles []string, want string) bool {
	for _, r := range roles {
		if r == want {
			return true
		}
	}
	return false
}

func webconsoleRoles(t *testing.T, addr, user string) []string {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	cli, err := mongo.Connect(ctx, options.Client().ApplyURI(authURI(e2eAdminUser, e2eAdminPassword, addr, "admin")))
	if err != nil {
		t.Fatalf("connect for usersInfo: %v", err)
	}
	defer func() {
		_ = cli.Disconnect(context.Background())
	}()
	var result bson.M
	if err := cli.Database("admin").RunCommand(ctx, bson.D{{Key: "usersInfo", Value: user}}).Decode(&result); err != nil {
		t.Fatalf("usersInfo: %v", err)
	}
	users, _ := result["users"].(bson.A)
	if len(users) != 1 {
		t.Fatalf("usersInfo returned %d users", len(users))
	}
	doc, _ := users[0].(bson.M)
	raw, _ := doc["roles"].(bson.A)
	out := make([]string, 0, len(raw))
	for _, item := range raw {
		roleDoc, _ := item.(bson.M)
		name, _ := roleDoc["role"].(string)
		out = append(out, name)
	}
	return out
}

func dropWebconsoleCustomRole(t *testing.T, addr string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	cli, err := mongo.Connect(ctx, options.Client().ApplyURI(authURI(e2eAdminUser, e2eAdminPassword, addr, "admin")))
	if err != nil {
		t.Fatalf("connect to revoke role: %v", err)
	}
	defer func() { _ = cli.Disconnect(context.Background()) }()
	err = cli.Database("admin").RunCommand(ctx, bson.D{
		{Key: "revokeRolesFromUser", Value: e2eWebUser},
		{Key: "roles", Value: bson.A{bson.D{{Key: "role", Value: webconsoleShStatusRole}, {Key: "db", Value: "admin"}}}},
	}).Err()
	if err != nil {
		t.Fatalf("revoke custom role: %v", err)
	}
}
