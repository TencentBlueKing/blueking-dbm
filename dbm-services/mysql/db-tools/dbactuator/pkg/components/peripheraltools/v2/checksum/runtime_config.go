package checksum

import (
	"bytes"
	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/mysql/db-tools/dbactuator/pkg/tools"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/osutil"
	"fmt"
	"os"
	"os/exec"
	"strings"
	"syscall"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"

	"github.com/pkg/errors"
)

func GenConfig(bkCloudId int64, nginxAddrs []string, ports []int) error {
	chownCmd := fmt.Sprintf(`chown -R mysql %s`, cst.ChecksumInstallPath)
	if _, err := osutil.ExecShellCommand(false, chownCmd); err != nil {
		logger.Error("chown %s to mysql failed: %s", cst.ChecksumInstallPath, err.Error())
		return err
	}

	t, err := tools.NewToolSetWithPick(tools.ToolMysqlTableChecksum)
	if err != nil {
		logger.Error(err.Error())
		return err
	}

	genCmdStr := fmt.Sprintf(
		"%s gen-config --bk-cloud-id %d --nginx-address %s",
		t.MustGet(tools.ToolMysqlTableChecksum),
		bkCloudId,
		strings.Join(nginxAddrs, ","),
	)
	for _, port := range ports {
		genCmdStr += fmt.Sprintf(" --port %d", port)
	}
	logger.Info(genCmdStr)

	cmd := exec.Command("sh", "-c", genCmdStr)
	cmd.Dir = cst.ChecksumInstallPath

	uid, gid, err := cmutil.GetOSUserId("mysql")
	if err != nil {
		logger.Error(err.Error())
		return err
	}
	if os.Getuid() != uid {
		if os.Getuid() != 0 {
			return fmt.Errorf("current user is not root, cannot switch to mysql")
		}
		cmd.SysProcAttr = &syscall.SysProcAttr{
			Credential: &syscall.Credential{
				Uid: uint32(uid),
				Gid: uint32(gid),
			},
		}
	}
	logger.Info(cmd.String())

	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	err = cmd.Run()
	if err != nil {
		logger.Error("%s: %s", err, stderr.String())
		return errors.Wrap(err, stderr.String())
	}

	return nil
}
