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

package main

import "dbm-services/common/dbha-v2/internal/cli/handler"

const (
	// Keep some lines for table header, pager status/help footer and breathing room.
	// The page size is fixed at command start and does not change on resize.
	dynamicLimitReservedRows = 10
	dynamicLimitMinRows      = 20
	dynamicLimitMaxRows      = 120
)

func dynamicPageLimit(height int) int {
	if height <= 0 {
		return dynamicLimitMinRows
	}

	limit := height - dynamicLimitReservedRows
	if limit < dynamicLimitMinRows {
		return dynamicLimitMinRows
	}
	if limit > dynamicLimitMaxRows {
		return dynamicLimitMaxRows
	}

	return limit
}

func resolveAdaptivePageLimit(opts handler.PageOptions, limitSet bool, height int, sizeErr error) int {
	if limitSet || opts.NoPager || opts.All || opts.Output != handler.OutputTable || sizeErr != nil {
		return opts.Limit
	}

	return dynamicPageLimit(height)
}
