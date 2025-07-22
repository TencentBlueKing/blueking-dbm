/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

package analysis

import (
	"context"
	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/workflow"
	"dbm-services/common/dbha-v2/pkg/gerrors"
	"dbm-services/common/dbha-v2/pkg/hanet"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"
)

type Service struct {
	wflow *workflow.Workflow
	dbs   []*hamysql.DB
}

func (s *Service) createStorage() error {
	epoints, err := hanet.NewEndpoints(config.Cfg.Storage.Endpoint)
	if err != nil {
		logger.Error("invalid storage configuration, %v", err)
		return gerrors.Newf(gerrors.InvalidConfiguration, "invalid storage configuration, %v", err)
	}

	for _, epoint := range epoints {
		db, err := hamysql.New(
			hamysql.OptionProto(epoint.Proto),
			hamysql.OptionIP(epoint.Host),
			hamysql.OptionPort(epoint.Port),
			hamysql.OptionDBName(hamodel.DatabaseName),
			hamysql.OptionUser(config.Cfg.Storage.User),
			hamysql.OptionPassword(config.Cfg.Storage.Password),
		)

		if err != nil {
			logger.Warn("create mysql storage failed, %v", err)
			continue
		}

		s.dbs = append(s.dbs, db)
	}

	if len(s.dbs) == 0 {
		logger.Error("not any usable db, endpoints(%s)", config.Cfg.Storage.Endpoint)
		return gerrors.Newf(gerrors.ComponentFailure, "not any usable db, endpoints(%s)", config.Cfg.Storage.Endpoint)
	}

	return nil
}

func (s *Service) createNotifier() error {
	return nil
}

func (s *Service) createWorkflow() error {
	wflow, err := workflow.New(config.Cfg.Workflow, s.dbs)
	if err != nil {
		return err
	}
	s.wflow = wflow
	return nil
}

func (s *Service) Run(ctx context.Context) error {
	// 1. create db storage
	if err := s.createStorage(); err != nil {
		return err
	}

	// 2. create notifier
	if err := s.createNotifier(); err != nil {
		return err
	}

	// 3. create workflow
	if err := s.createWorkflow(); err != nil {
		return err
	}

	// 4. run workflow
	return s.wflow.Run(ctx)
}

func (s *Service) Close() {
	s.wflow.Close()
}
